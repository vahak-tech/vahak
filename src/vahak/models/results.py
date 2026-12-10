"""Migration 4: pages and page_copies. Metadata only; bytes stay on the Vahan."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from vahak.models.base import Base, one_of, org_column, pk, tenant_fk, tenant_key


class Page(Base):
    __tablename__ = "pages"
    __table_args__ = (
        tenant_key(),
        tenant_fk("job_id", "jobs"),
        tenant_fk("attempt_id", "attempts"),
        tenant_fk("device_id", "devices"),
        tenant_fk("previous_page_id", "pages"),
        # Makes sync idempotent.
        UniqueConstraint("device_id", "client_uid"),
        # One stored result per attempt.
        UniqueConstraint("attempt_id"),
        Index(None, "org_id", "job_id", "fetched_at"),
        Index(None, "org_id", "url", "fetched_at"),
        Index(None, "org_id", "url", "required_tag", "fetched_at"),
    )

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    job_id: Mapped[UUID]
    attempt_id: Mapped[UUID]
    device_id: Mapped[UUID]
    client_uid: Mapped[str] = mapped_column(String(64))
    url: Mapped[str] = mapped_column(String(2048))
    final_url: Mapped[str | None] = mapped_column(String(2048))
    http_status: Mapped[int | None]
    error: Mapped[str | None]
    fetched_at: Mapped[datetime]
    content_hash: Mapped[str | None]
    size_bytes: Mapped[int | None]
    previous_page_id: Mapped[UUID | None]
    previous_hash: Mapped[str | None]
    changed: Mapped[bool | None]
    required_tag: Mapped[str] = mapped_column(String(64), default="")


class PageCopy(Base):
    __tablename__ = "page_copies"
    __table_args__ = (
        tenant_key(),
        tenant_fk("page_id", "pages"),
        tenant_fk("device_id", "devices"),
        tenant_fk("storage_target_id", "storage_targets"),
        tenant_fk("export_id", "exports"),
        tenant_fk("purge_request_id", "purge_requests"),
        one_of("location", ("device", "s3", "server")),
        one_of("status", ("pending", "stored", "failed")),
        Index(None, "org_id", "page_id"),
    )

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    page_id: Mapped[UUID]
    location: Mapped[str]
    status: Mapped[str]
    device_id: Mapped[UUID | None]
    storage_target_id: Mapped[UUID | None]
    export_id: Mapped[UUID | None]
    purge_request_id: Mapped[UUID | None]
    object_key: Mapped[str | None]
    size_bytes: Mapped[int | None]
    stored_at: Mapped[datetime | None]
    downloaded_at: Mapped[datetime | None]
    deleted_at: Mapped[datetime | None]
