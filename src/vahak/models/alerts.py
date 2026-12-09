"""Outbound alert channels and delivery logs (webhook, Slack, Discord, email)."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import JSON, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from vahak.models.base import Base, created_at, one_of, org_column, pk, tenant_fk, tenant_key

ALERT_KINDS = ("webhook", "slack", "discord", "email")
ALERT_EVENTS = (
    "content_changed",
    "job_completed",
    "job_failed",
    "host_blocked",
    "device_offline",
    "schedule_failed",
    "schedule_paused",
    "schedule_skipped",
)


class AlertChannel(Base):
    __tablename__ = "alert_channels"
    __table_args__ = (
        tenant_key(),
        tenant_fk("created_by_user_id", "users"),
        tenant_fk("source_id", "sources"),
        one_of("kind", ALERT_KINDS),
        Index(None, "org_id", "enabled"),
    )

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str]
    enabled: Mapped[bool] = mapped_column(default=True)
    # Trigger event types: subset of ALERT_EVENTS.
    events: Mapped[Any] = mapped_column(JSON, default=list)
    # Optional source_id filter (null = all sources in org).
    source_id: Mapped[UUID | None]
    # Target URL (webhook/slack/discord) or SMTP settings dict (email).
    endpoint_url: Mapped[str | None] = mapped_column(String(2048))
    # Encrypted JSON blob for webhook signing secret or SMTP password.
    secret_ciphertext: Mapped[str | None]
    config: Mapped[Any] = mapped_column(JSON, default=dict)
    created_by_user_id: Mapped[UUID | None]
    created_at: Mapped[datetime] = created_at()


class AlertDelivery(Base):
    __tablename__ = "alert_deliveries"
    __table_args__ = (
        tenant_key(),
        tenant_fk("channel_id", "alert_channels"),
        one_of("status", ("sent", "failed")),
        Index(None, "org_id", "channel_id", "created_at"),
    )

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    channel_id: Mapped[UUID]
    event_type: Mapped[str] = mapped_column(String(64))
    status: Mapped[str]
    http_status: Mapped[int | None]
    error: Mapped[str | None] = mapped_column(String(500))
    payload: Mapped[Any] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = created_at()
