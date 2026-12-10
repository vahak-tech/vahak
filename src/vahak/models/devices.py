"""Migration 2: devices, device_tokens, pairing_codes, device_commands, heartbeats."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import JSON, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from vahak.models.base import (
    Base,
    created_at,
    one_of,
    org_column,
    pk,
    tenant_fk,
    tenant_key,
)
from vahak_protocol.common import CommandType, DeviceStatus, PurgeMode


class Device(Base):
    __tablename__ = "devices"
    __table_args__ = (
        tenant_key(),
        UniqueConstraint("org_id", "name"),
        # Added in migration 3, once jobs exists.
        tenant_fk("assigned_job_id", "jobs"),
        one_of("status", DeviceStatus),
        one_of("purge_mode", PurgeMode),
        one_of("sandbox_status", ("ok", "unavailable", "unsafe", "disabled_by_owner")),
    )

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    name: Mapped[str]
    status: Mapped[str] = mapped_column(default=DeviceStatus.pending.value)
    egress_ip: Mapped[str | None]
    egress_ip_seen_at: Mapped[datetime | None]
    last_seen_at: Mapped[datetime | None]
    protocol_version: Mapped[str | None]
    vahan_version: Mapped[str | None]
    platform: Mapped[str | None]
    capabilities: Mapped[Any] = mapped_column(JSON, default=dict)
    owner_name: Mapped[str | None]
    owner_contact: Mapped[str | None]
    owner_note: Mapped[str | None]
    purge_mode: Mapped[str] = mapped_column(default=PurgeMode.off.value)
    paused: Mapped[bool] = mapped_column(default=False)
    assigned_job_id: Mapped[UUID | None]
    sandbox_status: Mapped[str | None]
    pinned_key_fingerprint: Mapped[str | None]
    tags: Mapped[Any] = mapped_column(JSON, default=list)
    paired_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]
    offline_alerted_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = created_at()


class DeviceToken(Base):
    __tablename__ = "device_tokens"
    __table_args__ = (
        tenant_key(),
        tenant_fk("device_id", "devices"),
        Index(None, "org_id", "device_id"),
    )

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    device_id: Mapped[UUID]
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = created_at()
    last_used_at: Mapped[datetime | None]
    expires_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]


class PairingCode(Base):
    __tablename__ = "pairing_codes"
    __table_args__ = (
        tenant_key(),
        tenant_fk("device_id", "devices"),
        tenant_fk("approved_by_user_id", "users"),
        tenant_fk("created_by_user_id", "users"),
        one_of("origin", ("pilot", "owner_request")),
        Index(None, "org_id", "device_id"),
    )

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    device_id: Mapped[UUID]
    origin: Mapped[str]
    # Globally unique: it is looked up before the org is known.
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime | None]
    used_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]
    approved_at: Mapped[datetime | None]
    approved_by_user_id: Mapped[UUID | None]
    failed_attempts: Mapped[int] = mapped_column(default=0)
    created_by_user_id: Mapped[UUID | None]
    delivered_via: Mapped[str | None]
    delivered_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = created_at()


class DeviceCommand(Base):
    __tablename__ = "device_commands"
    __table_args__ = (
        tenant_key(),
        tenant_fk("device_id", "devices"),
        tenant_fk("created_by_user_id", "users"),
        one_of("type", CommandType),
        one_of("status", ("pending", "delivered", "acked", "expired")),
        Index(None, "org_id", "device_id", "status"),
    )

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    device_id: Mapped[UUID]
    type: Mapped[str]
    payload: Mapped[Any] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(default="pending")
    created_by_user_id: Mapped[UUID | None]
    created_at: Mapped[datetime] = created_at()
    expires_at: Mapped[datetime]
    acked_at: Mapped[datetime | None]


class Heartbeat(Base):
    __tablename__ = "heartbeats"
    __table_args__ = (
        tenant_key(),
        tenant_fk("device_id", "devices"),
        Index(None, "org_id", "device_id", "at"),
    )

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    device_id: Mapped[UUID]
    at: Mapped[datetime]
    cpu_percent: Mapped[float]
    ram_percent: Mapped[float]
    active_job_id: Mapped[UUID | None]
