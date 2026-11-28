"""Migration 1: orgs, users, sessions, instance_settings, events."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import JSON, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from vahak.models.base import Base, created_at, org_column, pk, tenant_fk, tenant_key


class Org(Base):
    __tablename__ = "orgs"

    id: Mapped[UUID] = pk()
    name: Mapped[str]
    created_at: Mapped[datetime] = created_at()


class User(Base):
    __tablename__ = "users"
    __table_args__ = (tenant_key(),)

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    # Globally unique: it is looked up before the org is known.
    email: Mapped[str] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str]
    name: Mapped[str | None]
    # The demo login. Enforced by the server on every non-GET admin route.
    read_only: Mapped[bool] = mapped_column(default=False)
    disabled_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = created_at()


class AdminSession(Base):
    __tablename__ = "sessions"
    __table_args__ = (
        tenant_key(),
        tenant_fk("user_id", "users"),
        Index(None, "org_id", "user_id"),
    )

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    user_id: Mapped[UUID]
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = created_at()
    last_seen_at: Mapped[datetime]
    expires_at: Mapped[datetime]
    ip: Mapped[str | None]
    user_agent: Mapped[str | None]
    revoked_at: Mapped[datetime | None]


class InstanceSetting(Base):
    """Instance-wide, with no org_id on purpose."""

    __tablename__ = "instance_settings"

    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)
    updated_at: Mapped[datetime]


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (tenant_key(), Index(None, "org_id", "at"))

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    at: Mapped[datetime] = created_at()
    actor_type: Mapped[str]
    actor_id: Mapped[UUID | None]
    action: Mapped[str]
    object_type: Mapped[str | None]
    object_id: Mapped[UUID | None]
    detail: Mapped[Any] = mapped_column(JSON, default=dict)
