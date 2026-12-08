"""Migration 3: sources, rate limits, jobs, targets, bundles, attempts, shared state."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import JSON, Index, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from vahak.ids import utcnow
from vahak.models.base import (
    Base,
    created_at,
    one_of,
    org_column,
    pk,
    tenant_fk,
    tenant_key,
)
from vahak_protocol.common import (
    AttemptKind,
    AttemptStatus,
    BlockPolicy,
    JobStatus,
    Scope,
    StartMode,
    TargetStatus,
)


class Source(Base):
    __tablename__ = "sources"
    __table_args__ = (
        tenant_key(),
        tenant_fk("storage_target_id", "storage_targets"),
        one_of("block_policy", BlockPolicy),
        one_of("storage_mode", ("reactive", "periodic", "one_time")),
        Index(None, "org_id", "archived_at"),
    )

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    name: Mapped[str]
    base_url: Mapped[str]
    instruction: Mapped[Any | None] = mapped_column(JSON(none_as_null=True))
    instruction_version: Mapped[int | None]
    block_policy: Mapped[str] = mapped_column(default=BlockPolicy.auto.value)
    store_on_server: Mapped[bool] = mapped_column(default=False)
    # Gains its foreign key with the storage_targets table, after the deadline.
    storage_target_id: Mapped[UUID | None]
    storage_mode: Mapped[str | None]
    storage_interval: Mapped[int | None]
    total_runs: Mapped[int] = mapped_column(default=0)
    last_run_at: Mapped[datetime | None]
    last_run_status: Mapped[str | None]
    created_at: Mapped[datetime] = created_at()
    archived_at: Mapped[datetime | None]


class SourceRateLimit(Base):
    __tablename__ = "source_rate_limits"
    __table_args__ = (
        tenant_key(),
        tenant_fk("source_id", "sources"),
        UniqueConstraint("source_id", "scope", "name"),
        one_of("scope", Scope),
        Index(None, "org_id", "source_id"),
    )

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    source_id: Mapped[UUID]
    scope: Mapped[str]
    name: Mapped[str] = mapped_column(String(253))
    min_interval_ms: Mapped[int]
    max_concurrency: Mapped[int]
    created_at: Mapped[datetime] = created_at()


class Bundle(Base):
    __tablename__ = "bundles"
    __table_args__ = (
        tenant_key(),
        UniqueConstraint("org_id", "sha256"),
        tenant_fk("created_by_user_id", "users"),
    )

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    name: Mapped[str]
    version: Mapped[int]
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int]
    manifest: Mapped[Any] = mapped_column(JSON)
    signature: Mapped[str]
    signing_key_fingerprint: Mapped[str]
    created_by_user_id: Mapped[UUID | None]
    created_at: Mapped[datetime] = created_at()


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        tenant_key(),
        tenant_fk("source_id", "sources"),
        tenant_fk("parent_job_id", "jobs"),
        tenant_fk("bundle_id", "bundles"),
        tenant_fk("requested_by_user_id", "users"),
        tenant_fk("schedule_id", "job_schedules"),
        tenant_fk("on_complete_storage_target_id", "storage_targets"),
        one_of("status", JobStatus),
        one_of("start_mode", StartMode),
        one_of("on_complete_export_format", ("zip", "jsonl")),
        # In v1 a job feeds at most one follow-up job.
        Index(
            "uq_jobs_parent_job_id",
            "parent_job_id",
            unique=True,
            sqlite_where=text("parent_job_id IS NOT NULL"),
        ),
        Index(None, "org_id", "status", "queued_at"),
    )

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    source_id: Mapped[UUID]
    parent_job_id: Mapped[UUID | None]
    # A bundle reference: bundle_id, sha256, entrypoint, params.
    instruction: Mapped[Any | None] = mapped_column(JSON(none_as_null=True))
    instruction_version: Mapped[int | None]
    bundle_id: Mapped[UUID | None]
    start_mode: Mapped[str] = mapped_column(default=StartMode.after_endpoints.value)
    status: Mapped[str] = mapped_column(default=JobStatus.prepared.value)
    requested_by_user_id: Mapped[UUID | None]
    queued_at: Mapped[datetime | None]
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    total_pages: Mapped[int] = mapped_column(default=0)
    total_failed_urls: Mapped[int] = mapped_column(default=0)
    last_error: Mapped[str | None]
    parameters: Mapped[Any] = mapped_column(JSON, default=dict)
    schedule_id: Mapped[UUID | None]
    on_complete_export_format: Mapped[str | None]
    on_complete_storage_target_id: Mapped[UUID | None]
    on_complete_webhook_url: Mapped[str | None] = mapped_column(String(2048))
    on_complete_webhook_secret_ciphertext: Mapped[str | None]
    completion_sink_pending: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = created_at()


class JobTarget(Base):
    __tablename__ = "job_targets"
    __table_args__ = (
        tenant_key(),
        tenant_fk("job_id", "jobs"),
        tenant_fk("parsed_from_attempt_id", "attempts", use_alter=True),
        UniqueConstraint("job_id", "url"),
        one_of("status", TargetStatus),
        one_of("origin", ("manual", "parsed")),
        Index(None, "org_id", "job_id", "status", "created_at"),
    )

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    job_id: Mapped[UUID]
    url: Mapped[str] = mapped_column(String(2048))
    status: Mapped[str] = mapped_column(default=TargetStatus.pending.value)
    attempts_made: Mapped[int] = mapped_column(default=0)
    origin: Mapped[str] = mapped_column(default="manual")
    parsed_from_attempt_id: Mapped[UUID | None]
    created_at: Mapped[datetime] = created_at()
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class Attempt(Base):
    __tablename__ = "attempts"
    __table_args__ = (
        tenant_key(),
        tenant_fk("job_id", "jobs"),
        tenant_fk("target_id", "job_targets"),
        tenant_fk("device_id", "devices"),
        tenant_fk("retry_of", "attempts"),
        UniqueConstraint("target_id", "number"),
        one_of("status", AttemptStatus),
        one_of("kind", AttemptKind),
        # One live attempt per endpoint, and one per device.
        Index(
            "uq_attempts_running_target",
            "target_id",
            unique=True,
            sqlite_where=text("status = 'running'"),
        ),
        Index(
            "uq_attempts_running_device",
            "device_id",
            unique=True,
            sqlite_where=text("status = 'running'"),
        ),
        Index(None, "org_id", "job_id", "started_at"),
        Index(None, "status", "egress_ip"),
    )

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    job_id: Mapped[UUID]
    target_id: Mapped[UUID]
    device_id: Mapped[UUID]
    number: Mapped[int]
    retry_of: Mapped[UUID | None]
    status: Mapped[str] = mapped_column(default=AttemptStatus.running.value)
    http_status: Mapped[int | None]
    # The rate-limit key: an IP or an IPv6 /64.
    egress_ip: Mapped[str]
    # When the grant slot was issued (slot released SLOT_LIFE after this).
    started_at: Mapped[datetime]
    # Earliest time the Vahan may send the request (started_at + wait_ms).
    scheduled_start_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    error: Mapped[str | None]
    kind: Mapped[str | None]
    bytes_in: Mapped[int | None]
    bytes_out: Mapped[int | None]
    navigations_seen: Mapped[int | None]
    sandbox_exit_code: Mapped[int | None]
    sandbox_killed_by_limit: Mapped[str | None] = mapped_column(String(32))


class RateLimitState(Base):
    """What a site has seen from an IP, whoever owns the device. No org_id on purpose."""

    __tablename__ = "rate_limit_state"
    __table_args__ = (one_of("scope", Scope),)

    scope: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(253), primary_key=True)
    egress_ip: Mapped[str] = mapped_column(primary_key=True)
    last_request_at: Mapped[datetime | None]
    in_flight: Mapped[int] = mapped_column(default=0)
    backoff_until: Mapped[datetime | None]
    refusal_count: Mapped[int] = mapped_column(default=0)
    crawl_delay_ms: Mapped[int] = mapped_column(default=0)
    crawl_delay_until: Mapped[datetime | None]


class JobSchedule(Base):
    """Recurring interval or cron job trigger per source."""

    __tablename__ = "job_schedules"
    __table_args__ = (
        tenant_key(),
        tenant_fk("source_id", "sources"),
        tenant_fk("on_complete_storage_target_id", "storage_targets"),
        tenant_fk("created_by_user_id", "users"),
        one_of("kind", ("interval", "cron")),
        one_of("on_complete_export_format", ("zip", "jsonl")),
        Index(None, "org_id", "source_id"),
        Index(None, "enabled", "next_run_at"),
    )

    id: Mapped[UUID] = pk()
    org_id: Mapped[UUID] = org_column()
    source_id: Mapped[UUID]
    name: Mapped[str] = mapped_column(String(120))
    enabled: Mapped[bool] = mapped_column(default=True)
    kind: Mapped[str]
    interval_seconds: Mapped[int | None]
    cron_expr: Mapped[str | None] = mapped_column(String(120))
    urls: Mapped[Any] = mapped_column(JSON, default=list)
    parameters: Mapped[Any] = mapped_column(JSON, default=dict)
    allow_concurrent: Mapped[bool] = mapped_column(default=False)
    on_complete_export_format: Mapped[str | None]
    on_complete_storage_target_id: Mapped[UUID | None]
    on_complete_webhook_url: Mapped[str | None] = mapped_column(String(2048))
    on_complete_webhook_secret_ciphertext: Mapped[str | None]
    next_run_at: Mapped[datetime]
    last_run_at: Mapped[datetime | None]
    last_job_id: Mapped[UUID | None]
    created_by_user_id: Mapped[UUID | None]
    created_at: Mapped[datetime] = created_at()
