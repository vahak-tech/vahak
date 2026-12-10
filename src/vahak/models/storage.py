"""Storage targets, server page bodies, relay requests, exports and purges."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import Index, LargeBinary, String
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
from vahak_protocol.common import ExportStatus, PurgeStatus


class StorageTarget(Base):
    __tablename__ = "storage_targets"
    __table_args__ = (
        tenant_key(),
        one_of("kind", ("s3",)),
        Index(None, "org_id", "archived_at"),
    )

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    name: Mapped[str]
    kind: Mapped[str] = mapped_column(default="s3")
    endpoint_url: Mapped[str | None]
    region: Mapped[str]
    bucket: Mapped[str]
    prefix: Mapped[str] = mapped_column(default="")
    access_key_id: Mapped[str]
    secret_ciphertext: Mapped[str]
    access_key_preview: Mapped[str]
    created_at: Mapped[datetime] = created_at()
    archived_at: Mapped[datetime | None]


class PageBody(Base):
    """Self-hosted compressed page bytes when a source enables store_on_server."""

    __tablename__ = "page_bodies"
    __table_args__ = (
        tenant_key(),
        tenant_fk("page_id", "pages"),
        Index("uq_page_bodies_page_id", "page_id", unique=True),
    )

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    page_id: Mapped[UUID]
    content_gzip: Mapped[bytes] = mapped_column(LargeBinary)
    size_bytes: Mapped[int]
    sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = created_at()


class RelayRequest(Base):
    __tablename__ = "relay_requests"
    __table_args__ = (
        tenant_key(),
        tenant_fk("device_id", "devices"),
        tenant_fk("page_id", "pages"),
        tenant_fk("created_by_user_id", "users"),
        one_of("kind", ("fetch", "push")),
        one_of("status", ("pending", "completed", "expired", "failed")),
        Index(None, "org_id", "status", "expires_at"),
    )

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    device_id: Mapped[UUID]
    page_id: Mapped[UUID | None]
    kind: Mapped[str]
    status: Mapped[str] = mapped_column(default="pending")
    created_by_user_id: Mapped[UUID | None]
    expires_at: Mapped[datetime]
    completed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = created_at()


class Export(Base):
    __tablename__ = "exports"
    __table_args__ = (
        tenant_key(),
        tenant_fk("job_id", "jobs"),
        tenant_fk("source_id", "sources"),
        tenant_fk("storage_target_id", "storage_targets"),
        tenant_fk("created_by_user_id", "users"),
        one_of("format", ("zip", "jsonl", "csv")),
        one_of("status", ExportStatus),
        Index(None, "org_id", "created_at"),
    )

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    job_id: Mapped[UUID | None]
    source_id: Mapped[UUID | None]
    storage_target_id: Mapped[UUID | None]
    format: Mapped[str] = mapped_column(default="zip")
    status: Mapped[str] = mapped_column(default=ExportStatus.pending.value)
    object_key: Mapped[str | None]
    local_path: Mapped[str | None]
    total_pages: Mapped[int] = mapped_column(default=0)
    size_bytes: Mapped[int | None]
    changed_only: Mapped[bool] = mapped_column(default=False)
    unwrap_json: Mapped[bool] = mapped_column(default=False)
    error: Mapped[str | None]
    created_by_user_id: Mapped[UUID | None]
    completed_at: Mapped[datetime | None]
    expires_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = created_at()


class PurgeRequest(Base):
    __tablename__ = "purge_requests"
    __table_args__ = (
        tenant_key(),
        tenant_fk("created_by_user_id", "users"),
        one_of("scope", ("page", "job", "source", "device")),
        one_of("status", PurgeStatus),
        Index(None, "org_id", "created_at"),
    )

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    scope: Mapped[str]
    target_id: Mapped[UUID]
    status: Mapped[str] = mapped_column(default=PurgeStatus.pending.value)
    include_offloaded: Mapped[bool] = mapped_column(default=False)
    total_requested: Mapped[int] = mapped_column(default=0)
    deleted_count: Mapped[int] = mapped_column(default=0)
    created_by_user_id: Mapped[UUID | None]
    completed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = created_at()
