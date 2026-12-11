"""Commercial API endpoints for Pro+ recurring job schedules."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, update

from vahak.api import deps, views
from vahak.api.deps import Admin, app_state
from vahak.commercial.guard import require_feature
from vahak.commercial.schedules import service
from vahak.ids import utcnow
from vahak.models import Job, JobSchedule, ScheduleRun, Source
from vahak.services import jobs, trail
from vahak.services.access import get_owned, owned
from vahak.services.nudge import job_available

ProSchedules = Depends(require_feature("scheduled_jobs"))
Who = Depends(deps.admin)

router = APIRouter(prefix="/schedules", dependencies=[ProSchedules])


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewSchedule(_Strict):
    source_id: UUID
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["interval", "cron"]
    interval_seconds: int | None = Field(default=None, ge=60, le=31_536_000)
    cron_expr: str | None = Field(default=None, max_length=120)
    timezone: str = Field(default="UTC", min_length=1, max_length=64)
    jitter_seconds: int = Field(default=0, ge=0, le=3600)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    max_runs: int | None = Field(default=None, ge=1, le=1_000_000)
    quiet_window_start: str | None = Field(default=None, max_length=5)
    quiet_window_end: str | None = Field(default=None, max_length=5)
    quiet_window_policy: Literal["skip", "defer"] = "skip"
    urls: list[str] = Field(min_length=1, max_length=10_000)
    parameters: dict | None = None
    allow_concurrent: bool | None = None
    overlap_policy: Literal["skip", "allow", "queue", "cancel_previous"] | None = None
    misfire_policy: Literal["skip", "run_once", "catchup"] = "run_once"
    misfire_grace_seconds: int | None = Field(default=None, ge=1, le=86_400 * 30)
    max_consecutive_failures: int | None = Field(default=None, ge=1, le=100)
    enabled: bool = True
    on_complete_export_format: Literal["zip", "jsonl", "csv"] | None = None
    on_complete_storage_target_id: UUID | None = None
    on_complete_webhook_url: str | None = Field(default=None, max_length=2048)
    on_complete_webhook_secret: str | None = Field(default=None, max_length=512)
    on_complete_changed_only: bool = False
    on_complete_unwrap_json: bool = False
    target_tags: list[str] | None = Field(default=None, max_length=20)
    fanout_mode: Literal["any_one", "per_tag"] | None = None


class ScheduleChange(_Strict):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    enabled: bool | None = None
    kind: Literal["interval", "cron"] | None = None
    interval_seconds: int | None = Field(default=None, ge=60, le=31_536_000)
    cron_expr: str | None = Field(default=None, max_length=120)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    jitter_seconds: int | None = Field(default=None, ge=0, le=3600)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    max_runs: int | None = Field(default=None, ge=1, le=1_000_000)
    quiet_window_start: str | None = Field(default=None, max_length=5)
    quiet_window_end: str | None = Field(default=None, max_length=5)
    quiet_window_policy: Literal["skip", "defer"] | None = None
    urls: list[str] | None = Field(default=None, min_length=1, max_length=10_000)
    parameters: dict | None = None
    allow_concurrent: bool | None = None
    overlap_policy: Literal["skip", "allow", "queue", "cancel_previous"] | None = None
    misfire_policy: Literal["skip", "run_once", "catchup"] | None = None
    misfire_grace_seconds: int | None = Field(default=None, ge=1, le=86_400 * 30)
    max_consecutive_failures: int | None = Field(default=None, ge=1, le=100)
    on_complete_export_format: Literal["zip", "jsonl", "csv"] | None = None
    on_complete_storage_target_id: UUID | None = None
    on_complete_webhook_url: str | None = Field(default=None, max_length=2048)
    on_complete_webhook_secret: str | None = Field(default=None, max_length=512)
    on_complete_changed_only: bool | None = None
    on_complete_unwrap_json: bool | None = None
    target_tags: list[str] | None = Field(default=None, max_length=20)
    fanout_mode: Literal["any_one", "per_tag"] | None = None


class SchedulePreviewInput(_Strict):
    kind: Literal["interval", "cron"]
    interval_seconds: int | None = Field(default=None, ge=60, le=31_536_000)
    cron_expr: str | None = Field(default=None, max_length=120)
    timezone: str = Field(default="UTC", min_length=1, max_length=64)
    jitter_seconds: int = Field(default=0, ge=0, le=3600)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    quiet_window_start: str | None = Field(default=None, max_length=5)
    quiet_window_end: str | None = Field(default=None, max_length=5)
    quiet_window_policy: Literal["skip", "defer"] = "skip"
    count: int = Field(default=5, ge=1, le=20)


@router.get("")
async def list_schedules(
    request: Request,
    source_id: UUID | None = None,
    enabled: bool | None = None,
    who: Admin = Who,
):
    async with app_state(request).db.read() as session:
        q = owned(JobSchedule, who.org_id)
        if source_id is not None:
            await get_owned(session, Source, who.org_id, source_id)
            q = q.where(JobSchedule.source_id == source_id)
        if enabled is not None:
            q = q.where(JobSchedule.enabled.is_(enabled))
        rows = list(await session.scalars(q.order_by(JobSchedule.created_at.desc())))
        src_names = {s.id: s.name for s in await session.scalars(owned(Source, who.org_id))}
        return {
            "schedules": [
                views.schedule(r, src_names.get(r.source_id, ""), read_only=who.user.read_only)
                for r in rows
            ]
        }


@router.post("/preview")
async def preview_schedule(body: SchedulePreviewInput):
    upcoming = service.preview_runs(
        kind=body.kind,
        interval_seconds=body.interval_seconds,
        cron_expr=body.cron_expr,
        tz=body.timezone,
        jitter_seconds=body.jitter_seconds,
        starts_at=body.starts_at,
        ends_at=body.ends_at,
        quiet_window_start=body.quiet_window_start,
        quiet_window_end=body.quiet_window_end,
        quiet_window_policy=body.quiet_window_policy,
        count=body.count,
    )
    return {"timezone": body.timezone, "upcoming": upcoming}


@router.post("", status_code=201)
async def create_schedule(body: NewSchedule, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        row = await service.create_schedule(
            session,
            state,
            org_id=who.org_id,
            user_id=who.user.id,
            source_id=body.source_id,
            name=body.name,
            kind=body.kind,
            urls=body.urls,
            interval_seconds=body.interval_seconds,
            cron_expr=body.cron_expr,
            timezone_name=body.timezone,
            jitter_seconds=body.jitter_seconds,
            starts_at=body.starts_at,
            ends_at=body.ends_at,
            max_runs=body.max_runs,
            quiet_window_start=body.quiet_window_start,
            quiet_window_end=body.quiet_window_end,
            quiet_window_policy=body.quiet_window_policy,
            parameters=body.parameters,
            allow_concurrent=body.allow_concurrent,
            overlap_policy=body.overlap_policy,
            misfire_policy=body.misfire_policy,
            misfire_grace_seconds=body.misfire_grace_seconds,
            max_consecutive_failures=body.max_consecutive_failures,
            enabled=body.enabled,
            on_complete_export_format=body.on_complete_export_format,
            on_complete_storage_target_id=body.on_complete_storage_target_id,
            on_complete_webhook_url=body.on_complete_webhook_url,
            on_complete_webhook_secret=body.on_complete_webhook_secret,
            on_complete_changed_only=body.on_complete_changed_only,
            on_complete_unwrap_json=body.on_complete_unwrap_json,
            target_tags=body.target_tags,
            fanout_mode=body.fanout_mode,
        )
        src = await get_owned(session, Source, who.org_id, row.source_id)
        trail.record(
            session,
            who.org_id,
            "schedule_created",
            actor_type="user",
            actor_id=who.user.id,
            object_type="schedule",
            object_id=row.id,
            kind=row.kind,
        )
        view = views.schedule(row, src.name)
    state.wake_scheduler()
    state.hub.publish(who.org_id, "schedule", row.id)
    return view


@router.get("/{schedule_id}")
async def get_schedule(schedule_id: UUID, request: Request, who: Admin = Who):
    async with app_state(request).db.read() as session:
        row = await get_owned(session, JobSchedule, who.org_id, schedule_id)
        src = await get_owned(session, Source, who.org_id, row.source_id)
        return views.schedule(row, src.name, read_only=who.user.read_only)


@router.patch("/{schedule_id}")
async def patch_schedule(
    schedule_id: UUID, body: ScheduleChange, request: Request, who: Admin = Who
):
    state = app_state(request)
    async with state.db.write() as session:
        row = await get_owned(session, JobSchedule, who.org_id, schedule_id)
        await service.update_schedule(
            session,
            state,
            row,
            name=body.name,
            enabled=body.enabled,
            kind=body.kind,
            interval_seconds=body.interval_seconds,
            cron_expr=body.cron_expr,
            timezone_name=body.timezone,
            jitter_seconds=body.jitter_seconds,
            starts_at=body.starts_at,
            ends_at=body.ends_at,
            max_runs=body.max_runs,
            quiet_window_start=body.quiet_window_start,
            quiet_window_end=body.quiet_window_end,
            quiet_window_policy=body.quiet_window_policy,
            urls=body.urls,
            parameters=body.parameters,
            allow_concurrent=body.allow_concurrent,
            overlap_policy=body.overlap_policy,
            misfire_policy=body.misfire_policy,
            misfire_grace_seconds=body.misfire_grace_seconds,
            max_consecutive_failures=body.max_consecutive_failures,
            on_complete_export_format=body.on_complete_export_format,
            on_complete_storage_target_id=body.on_complete_storage_target_id,
            on_complete_webhook_url=body.on_complete_webhook_url,
            on_complete_webhook_secret=body.on_complete_webhook_secret,
            on_complete_changed_only=body.on_complete_changed_only,
            on_complete_unwrap_json=body.on_complete_unwrap_json,
            target_tags=body.target_tags,
            fanout_mode=body.fanout_mode,
            fields_set=body.model_fields_set,
        )
        src = await get_owned(session, Source, who.org_id, row.source_id)
        view = views.schedule(row, src.name)
    state.wake_scheduler()
    state.hub.publish(who.org_id, "schedule", schedule_id)
    return view


@router.post("/{schedule_id}/run")
async def trigger_schedule_now(schedule_id: UUID, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        row = await get_owned(session, JobSchedule, who.org_id, schedule_id)
        job = await service.trigger_schedule(
            session, row, utcnow(), user_id=who.user.id, force=True
        )
        assert job is not None
        source = await get_owned(session, Source, who.org_id, job.source_id)
        view = views.job(job, source.name, await jobs.counts(session, who.org_id, job.id))
    state.wake_scheduler()
    state.hub.publish(who.org_id, "job", job.id)
    await job_available(state, who.org_id)
    state.hub.publish(who.org_id, "schedule", schedule_id)
    return view


@router.get("/{schedule_id}/runs")
async def list_schedule_runs(
    schedule_id: UUID,
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    who: Admin = Who,
):
    async with app_state(request).db.read() as session:
        await get_owned(session, JobSchedule, who.org_id, schedule_id)
        base = owned(ScheduleRun, who.org_id).where(ScheduleRun.schedule_id == schedule_id)
        rows = list(
            await session.scalars(
                base.order_by(ScheduleRun.created_at.desc(), ScheduleRun.id.desc())
                .offset(offset)
                .limit(limit)
            )
        )
        return {"runs": [views.schedule_run(r) for r in rows]}


@router.delete("/{schedule_id}", status_code=204)
async def delete_schedule(schedule_id: UUID, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        row = await get_owned(session, JobSchedule, who.org_id, schedule_id)
        await session.execute(
            update(Job)
            .where(Job.org_id == who.org_id, Job.schedule_id == schedule_id)
            .values(schedule_id=None)
        )
        await session.execute(
            delete(ScheduleRun).where(
                ScheduleRun.org_id == who.org_id, ScheduleRun.schedule_id == schedule_id
            )
        )
        await session.flush()
        await session.delete(row)
    state.wake_scheduler()
    state.hub.publish(who.org_id, "schedule", schedule_id)
    return Response(status_code=204)
