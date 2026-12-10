"""Event-driven job completion sinks (auto-export to S3/disk + completion webhook)."""

from __future__ import annotations

import logging
from datetime import timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vahak.api.errors import ApiError
from vahak.commercial import alerts
from vahak.ids import new_id, utcnow
from vahak.models import Export, Job, Page, PageCopy, StorageTarget
from vahak.services import exports, settings, trail
from vahak.services.access import get_owned, owned
from vahak.state import AppState
from vahak_protocol.common import JobStatus
from vahak_protocol.errors import ErrorCode

log = logging.getLogger("vahak.sinks")
WAIT_FOR_OFFLOAD = timedelta(seconds=60)


async def validate_sink_fields(
    session: AsyncSession,
    state: AppState,
    org_id: UUID,
    *,
    fmt: str | None,
    storage_target_id: UUID | None,
    webhook_url: str | None,
) -> str | None:
    if fmt is not None and fmt not in ("zip", "jsonl", "csv"):
        raise ApiError(
            ErrorCode.invalid_request, "on_complete_export_format must be 'zip', 'jsonl', or 'csv'."
        )
    if storage_target_id is not None:
        target = await get_owned(session, StorageTarget, org_id, storage_target_id)
        if target.archived_at is not None:
            raise ApiError(ErrorCode.conflict, "Storage target is archived.")
    if webhook_url:
        allow_private = bool(await settings.get(session, settings.ALLOW_PRIVATE_STORAGE))
        return alerts.validate_webhook_url(webhook_url, allow_private=allow_private, state=state)
    return None


async def _job_ready_for_sink(session: AsyncSession, job: Job, *, force: bool) -> bool:
    if not job.completion_sink_pending:
        return False
    if not job.on_complete_export_format or force:
        return True
    succeeded_ids = list(
        await session.scalars(
            owned(Page, job.org_id)
            .with_only_columns(Page.id)
            .where(Page.job_id == job.id, Page.error.is_(None))
        )
    )
    if not succeeded_ids:
        return True
    offloaded_ids = set(
        await session.scalars(
            owned(PageCopy, job.org_id)
            .with_only_columns(PageCopy.page_id)
            .where(
                PageCopy.page_id.in_(succeeded_ids),
                PageCopy.location.in_(("s3", "server")),
                PageCopy.status == "stored",
                PageCopy.deleted_at.is_(None),
            )
        )
    )
    return len(offloaded_ids) >= len(succeeded_ids)


async def finalize_job_sink(
    state: AppState, org_id: UUID, job_id: UUID, *, force: bool = False
) -> bool:
    """Execute auto-export and/or completion webhook for a finished job once ready."""
    export_row: Export | None = None
    webhook_url: str | None = None
    webhook_secret: str | None = None
    allow_private = False
    payload: dict | None = None

    async with state.db.write() as session:
        job = await get_owned(session, Job, org_id, job_id)
        if not await _job_ready_for_sink(session, job, force=force):
            return False

        allow_private = bool(await settings.get(session, settings.ALLOW_PRIVATE_STORAGE))
        fmt = job.on_complete_export_format
        target_id = job.on_complete_storage_target_id
        webhook_url = job.on_complete_webhook_url
        if job.on_complete_webhook_secret_ciphertext:
            webhook_secret = state.keys.decrypt_secret(job.on_complete_webhook_secret_ciphertext)

        changed_count = len(
            list(
                await session.scalars(
                    owned(Page, org_id)
                    .with_only_columns(Page.id)
                    .where(Page.job_id == job.id, Page.changed.is_(True))
                )
            )
        )

        if fmt:
            if job.on_complete_changed_only and changed_count == 0:
                trail.record(
                    session,
                    org_id,
                    "completion_sink_skipped",
                    object_type="job",
                    object_id=job.id,
                    detail="No changed pages to export.",
                )
            else:
                try:
                    export_row = await exports.create_export(
                        session,
                        state,
                        org_id=org_id,
                        user_id=None,
                        fmt=fmt,
                        job_id=job.id,
                        storage_target_id=target_id,
                        changed_only=job.on_complete_changed_only,
                        unwrap_json=job.on_complete_unwrap_json,
                    )
                except ApiError as exc:
                    log.warning("completion export skipped for job %s: %s", job.id, exc.message)
                    trail.record(
                        session,
                        org_id,
                        "completion_sink_failed",
                        object_type="job",
                        object_id=job.id,
                        detail=exc.message,
                    )
                else:
                    trail.record(
                        session,
                        org_id,
                        "export_created",
                        object_type="export",
                        object_id=export_row.id,
                        format=fmt,
                        job_id=str(job.id),
                    )

        job.completion_sink_pending = False
        payload = {
            "job_id": str(job.id),
            "parent_job_id": str(job.parent_job_id) if job.parent_job_id else None,
            "source_id": str(job.source_id),
            "schedule_id": str(job.schedule_id) if job.schedule_id else None,
            "status": job.status,
            "total_pages": job.total_pages,
            "total_failed_urls": job.total_failed_urls,
            "changed_pages": changed_count,
            "finished_at": job.finished_at.isoformat() if job.finished_at else None,
            "export": (
                {
                    "id": str(export_row.id),
                    "format": export_row.format,
                    "object_key": export_row.object_key,
                    "local_path": export_row.local_path,
                    "size_bytes": export_row.size_bytes,
                    "total_pages": export_row.total_pages,
                }
                if export_row is not None
                else None
            ),
        }

    if webhook_url and payload is not None:
        ok, status_code, err = await alerts.send_http_webhook(
            state,
            webhook_url,
            {
                "id": str(new_id()),
                "event": "job_sink",
                "occurred_at": utcnow().isoformat(),
                "data": payload,
            },
            event_type="job_sink",
            delivery_id=new_id(),
            secret=webhook_secret,
            allow_private=allow_private,
        )
        if not ok:
            async with state.db.write() as session:
                trail.record(
                    session,
                    org_id,
                    "completion_sink_failed",
                    object_type="job",
                    object_id=job_id,
                    http_status=status_code,
                    detail=err or "webhook_failed",
                )
    if export_row is not None:
        state.hub.publish(org_id, "export", export_row.id)
    return True


async def process_pending_sinks(state: AppState, now) -> None:
    cutoff = now - WAIT_FOR_OFFLOAD
    async with state.db.read() as session:
        rows = list(
            await session.execute(
                select(Job.org_id, Job.id, Job.finished_at).where(
                    Job.completion_sink_pending.is_(True),
                    Job.status.in_(
                        (JobStatus.completed.value, JobStatus.partially_completed.value)
                    ),
                )
            )
        )
    for org_id, job_id, finished_at in rows:
        force = finished_at is not None and finished_at <= cutoff
        await finalize_job_sink(state, org_id, job_id, force=force)
