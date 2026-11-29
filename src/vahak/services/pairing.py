"""Pairing: approval-gated requests, single-use codes and device tokens.

Only hashes of codes and tokens are stored. The caller supplies the write
transaction, so a code is consumed and its token minted together.
"""

import secrets
from datetime import timedelta
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from vahak.api.errors import ApiError
from vahak.auth.keys import Keys, sha256_hex
from vahak.ids import utcnow
from vahak.models import Device, DeviceToken, PairingCode
from vahak.services import trail
from vahak.services.access import get_owned, owned
from vahak_protocol.common import DeviceStatus
from vahak_protocol.errors import ErrorCode
from vahak_protocol.pairing import (
    DEVICE_TOKEN_PREFIX,
    PAIRING_CODE_ALPHABET,
    PAIRING_CODE_LENGTH,
    PairingCompleteRequest,
    PairingRequestRequest,
)

OWNER_CODE_TTL = timedelta(minutes=10)
ROTATION_GRACE = timedelta(minutes=5)
MAX_PENDING_REQUESTS = 20  # proposed


def invalid_code() -> ApiError:
    # One answer for wrong, used, revoked and expired, so a guesser learns nothing.
    return ApiError(ErrorCode.pairing_code_invalid, "The pairing code is not valid.")


def new_code() -> str:
    return "".join(secrets.choice(PAIRING_CODE_ALPHABET) for _ in range(PAIRING_CODE_LENGTH))


async def unique_name(session: AsyncSession, org_id: UUID, wanted: str) -> str:
    taken = set(await session.scalars(select(Device.name).where(Device.org_id == org_id)))
    if wanted not in taken:
        return wanted
    number = 2
    while f"{wanted} ({number})" in taken:
        number += 1
    return f"{wanted} ({number})"


async def _add_code(
    session: AsyncSession, keys: Keys, device: Device, **fields
) -> tuple[PairingCode, str]:
    code = new_code()
    row = PairingCode(
        org_id=device.org_id, device_id=device.id, code_hash=keys.pairing_code_hash(code), **fields
    )
    session.add(row)
    await session.flush()
    return row, code


async def admin_create(
    session: AsyncSession, keys: Keys, org_id: UUID, user_id: UUID, device_name: str
) -> tuple[PairingCode, str]:
    """The admin's own code needs no approval and does not expire."""
    device = Device(org_id=org_id, name=await unique_name(session, org_id, device_name))
    session.add(device)
    await session.flush()
    return await _add_code(
        session,
        keys,
        device,
        origin="pilot",
        created_by_user_id=user_id,
        delivered_via="admin",
        delivered_at=utcnow(),
    )


async def owner_request(
    session: AsyncSession, org_id: UUID, body: PairingRequestRequest, ip: str
) -> Device:
    """Make a pending device that only the admin sees. No code exists yet."""
    pending = await session.scalar(
        select(func.count())
        .select_from(Device)
        .where(
            Device.org_id == org_id,
            Device.status == DeviceStatus.pending.value,
            Device.id.not_in(
                select(PairingCode.device_id).where(
                    PairingCode.org_id == org_id, PairingCode.origin == "pilot"
                )
            ),
        )
    )
    if pending >= MAX_PENDING_REQUESTS:
        raise ApiError(
            ErrorCode.rate_limited,
            "Too many requests are waiting for approval.",
            retry_after_s=3600,
        )
    owner = body.owner
    device = Device(
        org_id=org_id,
        name=await unique_name(session, org_id, body.device_name),
        platform=body.platform,
        vahan_version=body.vahan_version,
        protocol_version=body.protocol_version,
        egress_ip=ip,
        egress_ip_seen_at=utcnow(),
        owner_name=owner.name if owner else None,
        owner_contact=owner.contact if owner else None,
        owner_note=owner.note if owner else None,
    )
    session.add(device)
    await session.flush()
    trail.record(
        session,
        org_id,
        "pairing_requested",
        actor_type="device",
        object_type="device",
        object_id=device.id,
        ip=ip,
    )
    return device


async def awaiting_approval(session: AsyncSession, org_id: UUID) -> list[Device]:
    """Pending devices with no code at all: owner requests not yet approved."""
    query = (
        owned(Device, org_id)
        .where(
            Device.status == DeviceStatus.pending.value,
            Device.id.not_in(select(PairingCode.device_id).where(PairingCode.org_id == org_id)),
        )
        .order_by(Device.created_at)
    )
    return list(await session.scalars(query))


async def approve(
    session: AsyncSession, keys: Keys, org_id: UUID, user_id: UUID, request_id: UUID
) -> tuple[PairingCode, str]:
    """Generate the code now, so its 10 minutes start at approval."""
    waiting = {d.id: d for d in await awaiting_approval(session, org_id)}
    device = waiting.get(request_id)
    if device is None:
        await get_owned(session, Device, org_id, request_id)
        raise ApiError(ErrorCode.conflict, "This request is no longer waiting for approval.")
    now = utcnow()
    # Self-hosted has no email, so the admin passes the code on.
    return await _add_code(
        session,
        keys,
        device,
        origin="owner_request",
        approved_at=now,
        approved_by_user_id=user_id,
        expires_at=now + OWNER_CODE_TTL,
        delivered_via="admin",
        delivered_at=now,
    )


def code_is_live(row: PairingCode) -> bool:
    return (
        row.used_at is None
        and row.revoked_at is None
        and (row.expires_at is None or row.expires_at > utcnow())
    )


async def revoke_code(session: AsyncSession, org_id: UUID, code_id: UUID) -> PairingCode:
    row = await get_owned(session, PairingCode, org_id, code_id)
    if not code_is_live(row):
        raise ApiError(ErrorCode.conflict, "This code is no longer in use.")
    row.revoked_at = utcnow()
    return row


async def rotate_code(
    session: AsyncSession, keys: Keys, org_id: UUID, user_id: UUID, code_id: UUID
) -> tuple[PairingCode, str]:
    old = await revoke_code(session, org_id, code_id)
    device = await get_owned(session, Device, org_id, old.device_id)
    fields = dict(
        origin=old.origin, created_by_user_id=user_id, delivered_via="admin", delivered_at=utcnow()
    )
    if old.origin == "owner_request":
        fields |= dict(
            approved_at=old.approved_at,
            approved_by_user_id=old.approved_by_user_id,
            expires_at=utcnow() + OWNER_CODE_TTL,
        )
    return await _add_code(session, keys, device, **fields)


def _new_token(session: AsyncSession, device: Device) -> str:
    token = DEVICE_TOKEN_PREFIX + secrets.token_urlsafe(32)
    session.add(
        DeviceToken(org_id=device.org_id, device_id=device.id, token_hash=sha256_hex(token))
    )
    return token


async def complete(
    session: AsyncSession, keys: Keys, body: PairingCompleteRequest, ip: str
) -> tuple[Device, str]:
    """Consume the code, mark the device paired and mint its token, all together."""
    # The org is unknown until the code is found, so this one lookup is global.
    code_hash = keys.pairing_code_hash(body.code)
    row = await session.scalar(select(PairingCode).where(PairingCode.code_hash == code_hash))
    if row is None or not code_is_live(row):
        raise invalid_code()
    device = await get_owned(session, Device, row.org_id, row.device_id)
    if device.status != DeviceStatus.pending.value:
        raise invalid_code()
    now = utcnow()
    consumed = await session.execute(
        update(PairingCode)
        .where(PairingCode.id == row.id, PairingCode.used_at.is_(None))
        .values(used_at=now)
    )
    if consumed.rowcount != 1:
        raise invalid_code()
    device.status = DeviceStatus.paired.value
    device.paired_at = device.last_seen_at = now
    device.protocol_version = body.protocol_version
    device.vahan_version = body.vahan_version
    device.platform = body.platform
    device.egress_ip, device.egress_ip_seen_at = ip, now
    if body.purge_mode:
        device.purge_mode = body.purge_mode.value
    if body.network:
        device.capabilities = {**device.capabilities, "network": body.network.model_dump()}
    token = _new_token(session, device)
    trail.record(
        session,
        device.org_id,
        "device_paired",
        actor_type="device",
        actor_id=device.id,
        object_type="device",
        object_id=device.id,
        name=device.name,
        platform=device.platform,
        ip=ip,
    )
    return device, token


async def rotate_token(session: AsyncSession, device: Device) -> str:
    """The old token keeps working for 5 minutes, so a lost response is recoverable."""
    until = utcnow() + ROTATION_GRACE
    tokens = await session.scalars(
        owned(DeviceToken, device.org_id).where(
            DeviceToken.device_id == device.id, DeviceToken.revoked_at.is_(None)
        )
    )
    for token in tokens:
        if token.expires_at is None or token.expires_at > until:
            token.expires_at = until
    trail.record(
        session,
        device.org_id,
        "token_rotated",
        actor_type="device",
        actor_id=device.id,
        object_type="device",
        object_id=device.id,
    )
    return _new_token(session, device)


async def revoke_device(
    session: AsyncSession, org_id: UUID, user_id: UUID, device_id: UUID
) -> Device:
    device = await get_owned(session, Device, org_id, device_id)
    if device.status == DeviceStatus.revoked.value:
        return device
    now = utcnow()
    device.status, device.revoked_at = DeviceStatus.revoked.value, now
    device.assigned_job_id = None
    await session.execute(
        update(DeviceToken)
        .where(
            DeviceToken.org_id == org_id,
            DeviceToken.device_id == device_id,
            DeviceToken.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    await session.execute(
        update(PairingCode)
        .where(
            PairingCode.org_id == org_id,
            PairingCode.device_id == device_id,
            PairingCode.used_at.is_(None),
            PairingCode.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    trail.record(
        session,
        org_id,
        "device_revoked",
        actor_type="user",
        actor_id=user_id,
        object_type="device",
        object_id=device_id,
        name=device.name,
    )
    return device
