"""Recurring cron/interval job schedules."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vahak.api.errors import ApiError
from vahak.commercial import alerts
from vahak.ids import utcnow
from vahak.models import Job, JobSchedule, Source, StorageTarget
from vahak.services import cron, jobs, settings, trail
from vahak.services.access import get_owned
from vahak.state import AppState
from vahak_protocol.common import JobStatus
from vahak_protocol.errors import ErrorCode

MIN_INTERVAL_SECONDS = 60


def compute_next_run(
    kind: str, interval_seconds: int | None, cron_expr: str | None, after: datetime
) -> datetime:
    if kind == "interval":
        if interval_seconds is None or interval_seconds < MIN_INTERVAL_SECONDS:
            raise ApiError(
                ErrorCode.invalid_request,
                f"interval_seconds must be at least {MIN_INTERVAL_SECONDS}.",
            )
        return after + timedelta(seconds=interval_seconds)
    if kind == "cron":
        if not cron_expr:
            raise ApiError(ErrorCode.invalid_request, "cron_expr is required for cron schedules.")
        try:
            return cron.next_cron_time(cron_expr, after)
        except ValueError as exc:
            raise ApiError(ErrorCode.invalid_request, str(exc)) from exc
    raise ApiError(ErrorCode.invalid_request, f"Unsupported schedule kind: {kind}")


async def _validate_sink_fields(
    session: AsyncSession,
    state: AppState,
    org_id: UUID,
    *,
    fmt: str | None,
    storage_target_id: UUID | None,
    webhook_url: str | None,
) -> str | None:
    if fmt is not None and fmt not in ("zip", "jsonl"):
        raise ApiError(
            ErrorCode.invalid_request, "on_complete_export_format must be 'zip' or 'jsonl'."
        )
    if storage_target_id is not None:
        target = await get_owned(session, StorageTarget, org_id, storage_target_id)
        if target.archived_at is not None:
            raise ApiError(ErrorCode.conflict, "Storage target is archived.")
    if webhook_url:
        allow_private = bool(await settings.get(session, settings.ALLOW_PRIVATE_STORAGE))
        return alerts.validate_webhook_url(webhook_url, allow_private=allow_private, state=state)
    return None


async def create_schedule(
    session: AsyncSession,
    state: AppState,
    *,
    org_id: UUID,
    user_id: UUID | None,
    source_id: UUID,
    name: str,
    kind: str,
    urls: list[str],
    interval_seconds: int | None = None,
    cron_expr: str | None = None,
    parameters: dict[str, Any] | None = None,
    allow_concurrent: bool = False,
    enabled: bool = True,
    on_complete_export_format: str | None = None,
    on_complete_storage_target_id: UUID | None = None,
    on_complete_webhook_url: str | None = None,
    on_complete_webhook_secret: str | None = None,
) -> JobSchedule:
    source = await get_owned(session, Source, org_id, source_id)
    if source.archived_at is not None:
        raise ApiError(ErrorCode.conflict, "The source is archived.")
    clean_name = name.strip()
    if not clean_name:
        raise ApiError(ErrorCode.invalid_request, "Schedule name cannot be empty.")
    cleaned_urls = jobs.clean_urls(urls)
    if not cleaned_urls:
        raise ApiError(ErrorCode.invalid_request, "Give at least one endpoint URL.")
    clean_webhook = await _validate_sink_fields(
        session,
        state,
        org_id,
        fmt=on_complete_export_format,
        storage_target_id=on_complete_storage_target_id,
        webhook_url=on_complete_webhook_url,
    )
    now = utcnow()
    next_run = compute_next_run(kind, interval_seconds, cron_expr, now)
    row = JobSchedule(
        org_id=org_id,
        source_id=source_id,
        name=clean_name,
        enabled=enabled,
        kind=kind,
        interval_seconds=interval_seconds if kind == "interval" else None,
        cron_expr=cron_expr.strip() if (kind == "cron" and cron_expr) else None,
        urls=cleaned_urls,
        parameters=dict(parameters or {}),
        allow_concurrent=allow_concurrent,
        on_complete_export_format=on_complete_export_format,
        on_complete_storage_target_id=on_complete_storage_target_id,
        on_complete_webhook_url=clean_webhook,
        on_complete_webhook_secret_ciphertext=(
            state.keys.encrypt_secret(on_complete_webhook_secret)
            if on_complete_webhook_secret
            else None
        ),
        next_run_at=next_run,
        created_by_user_id=user_id,
    )
    session.add(row)
    await session.flush()
    return row


async def update_schedule(
    session: AsyncSession,
    state: AppState,
    row: JobSchedule,
    *,
    name: str | None = None,
    enabled: bool | None = None,
    kind: str | None = None,
    interval_seconds: int | None = None,
    cron_expr: str | None = None,
    urls: list[str] | None = None,
    parameters: dict[str, Any] | None = None,
    allow_concurrent: bool | None = None,
    on_complete_export_format: str | None = None,
    on_complete_storage_target_id: UUID | None = None,
    on_complete_webhook_url: str | None = None,
    on_complete_webhook_secret: str | None = None,
    fields_set: set[str] | None = None,
) -> JobSchedule:
    fs = fields_set or set()
    if name is not None:
        clean = name.strip()
        if not clean:
            raise ApiError(ErrorCode.invalid_request, "Schedule name cannot be empty.")
        row.name = clean
    if enabled is not None:
        row.enabled = enabled
    if urls is not None:
        cleaned_urls = jobs.clean_urls(urls)
        if not cleaned_urls:
            raise ApiError(ErrorCode.invalid_request, "Give at least one endpoint URL.")
        row.urls = cleaned_urls
    if parameters is not None:
        row.parameters = dict(parameters)
    if allow_concurrent is not None:
        row.allow_concurrent = allow_concurrent
    if "on_complete_export_format" in fs:
        row.on_complete_export_format = on_complete_export_format
    if "on_complete_storage_target_id" in fs:
        row.on_complete_storage_target_id = on_complete_storage_target_id
    if "on_complete_webhook_url" in fs:
        row.on_complete_webhook_url = on_complete_webhook_url
    if "on_complete_webhook_secret" in fs:
        row.on_complete_webhook_secret_ciphertext = (
            state.keys.encrypt_secret(on_complete_webhook_secret)
            if on_complete_webhook_secret
            else None
        )
    row.on_complete_webhook_url = await _validate_sink_fields(
        session,
        state,
        row.org_id,
        fmt=row.on_complete_export_format,
        storage_target_id=row.on_complete_storage_target_id,
        webhook_url=row.on_complete_webhook_url,
    )

    recompute = kind is not None or interval_seconds is not None or cron_expr is not None
    if kind is not None:
        row.kind = kind
    if interval_seconds is not None:
        row.interval_seconds = interval_seconds
    if cron_expr is not None:
        row.cron_expr = cron_expr.strip()
    if recompute or (enabled is True and row.next_run_at <= utcnow()):
        row.next_run_at = compute_next_run(row.kind, row.interval_seconds, row.cron_expr, utcnow())
    return row


async def trigger_schedule(
    session: AsyncSession,
    schedule: JobSchedule,
    now: datetime,
    *,
    user_id: UUID | None = None,
    force: bool = False,
) -> Job | None:
    source = await get_owned(session, Source, schedule.org_id, schedule.source_id)
    if source.archived_at is not None or source.instruction is None:
        if not force:
            schedule.next_run_at = compute_next_run(
                schedule.kind, schedule.interval_seconds, schedule.cron_expr, now
            )
            trail.record(
                session,
                schedule.org_id,
                "schedule_skipped",
                object_type="schedule",
                object_id=schedule.id,
                reason="source_archived_or_unbundled",
            )
            return None
        raise ApiError(ErrorCode.conflict, "Source is archived or has no script.")

    if not force and not schedule.allow_concurrent and schedule.last_job_id is not None:
        prev = await session.get(Job, schedule.last_job_id)
        if prev is not None and prev.status in (
            JobStatus.prepared.value,
            JobStatus.queued.value,
            JobStatus.running.value,
            JobStatus.paused.value,
        ):
            schedule.next_run_at = compute_next_run(
                schedule.kind, schedule.interval_seconds, schedule.cron_expr, now
            )
            return None

    job = await jobs.create(
        session,
        schedule.org_id,
        user_id,
        schedule.source_id,
        list(schedule.urls or []),
        start=True,
        parameters=dict(schedule.parameters or {}),
        schedule_id=schedule.id,
        on_complete_export_format=schedule.on_complete_export_format,
        on_complete_storage_target_id=schedule.on_complete_storage_target_id,
        on_complete_webhook_url=schedule.on_complete_webhook_url,
        on_complete_webhook_secret_ciphertext=schedule.on_complete_webhook_secret_ciphertext,
    )
    schedule.last_run_at = now
    schedule.last_job_id = job.id
    if not force or schedule.next_run_at <= now:
        schedule.next_run_at = compute_next_run(
            schedule.kind, schedule.interval_seconds, schedule.cron_expr, now
        )
    trail.record(
        session,
        schedule.org_id,
        "schedule_triggered",
        actor_type="user" if user_id else "system",
        actor_id=user_id,
        object_type="schedule",
        object_id=schedule.id,
        job_id=str(job.id),
    )
    return job


async def run_due_schedules(session: AsyncSession, now: datetime) -> list[Job]:
    due = list(
        await session.scalars(
            select(JobSchedule)
            .where(JobSchedule.enabled.is_(True), JobSchedule.next_run_at <= now)
            .order_by(JobSchedule.next_run_at, JobSchedule.id)
        )
    )
    created: list[Job] = []
    for sched in due:
        job = await trigger_schedule(session, sched, now)
        if job is not None:
            created.append(job)
    return created
