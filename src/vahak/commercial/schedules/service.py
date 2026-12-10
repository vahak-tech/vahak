"""Commercial recurring job scheduling service (Pro+ feature)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vahak.api.errors import ApiError
from vahak.commercial.schedules import cron
from vahak.commercial.store import current_entitlements
from vahak.ids import new_id, utcnow
from vahak.models import DeviceCommand, Job, JobSchedule, ScheduleRun, Source
from vahak.services import jobs, sinks, tags, trail
from vahak.services.access import get_owned, owned
from vahak.state import AppState
from vahak_protocol.common import JobStatus
from vahak_protocol.errors import ErrorCode

log = logging.getLogger("vahak.schedules")

MIN_INTERVAL_SECONDS = 60
MAX_CATCHUP_PER_PASS = 10
ACTIVE_JOB_STATUSES = (
    JobStatus.prepared.value,
    JobStatus.queued.value,
    JobStatus.running.value,
    JobStatus.paused.value,
)
OVERLAP_POLICIES = ("skip", "allow", "queue", "cancel_previous")
MISFIRE_POLICIES = ("skip", "run_once", "catchup")
QUIET_POLICIES = ("skip", "defer")


@dataclass
class DuePassResult:
    """Outputs and post-commit notifications produced by a scheduler pass."""

    jobs: list[Job] = field(default_factory=list)
    commands: list[DeviceCommand] = field(default_factory=list)
    schedule_ids_touched: set[tuple[UUID, UUID]] = field(default_factory=set)
    alerts_to_emit: list[tuple[UUID, str, dict[str, Any], UUID]] = field(default_factory=list)


def _aware_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _validate_tz_and_window(
    tz: str, quiet_start: str | None, quiet_end: str | None
) -> tuple[str, str | None, str | None]:
    clean_tz = (tz or "UTC").strip() or "UTC"
    try:
        cron.resolve_timezone(clean_tz)
        qs, qe = cron.normalize_quiet_window(quiet_start, quiet_end)
    except ValueError as exc:
        raise ApiError(ErrorCode.invalid_request, str(exc)) from exc
    return clean_tz, qs, qe


def _compute_raw_slot(
    kind: str,
    interval_seconds: int | None,
    cron_expr: str | None,
    tz: str,
    after: datetime,
) -> datetime:
    after_utc = _aware_utc(after)
    assert after_utc is not None
    if kind == "interval":
        if interval_seconds is None or interval_seconds < MIN_INTERVAL_SECONDS:
            raise ApiError(
                ErrorCode.invalid_request,
                f"interval_seconds must be at least {MIN_INTERVAL_SECONDS}.",
            )
        return after_utc + timedelta(seconds=interval_seconds)
    if kind == "cron":
        if not cron_expr:
            raise ApiError(ErrorCode.invalid_request, "cron_expr is required for cron schedules.")
        try:
            return cron.next_cron_time(cron_expr, after_utc, tz=tz)
        except ValueError as exc:
            raise ApiError(ErrorCode.invalid_request, str(exc)) from exc
    raise ApiError(ErrorCode.invalid_request, f"Unsupported schedule kind: {kind}")


def compute_next_slot(
    kind: str,
    interval_seconds: int | None,
    cron_expr: str | None,
    tz: str,
    after: datetime,
    *,
    starts_at: datetime | None = None,
    quiet_start: str | None = None,
    quiet_end: str | None = None,
    quiet_policy: str = "skip",
) -> datetime:
    """Compute the next canonical grid slot respecting starts_at and defer quiet windows."""
    after_utc = _aware_utc(after)
    assert after_utc is not None
    start_utc = _aware_utc(starts_at)

    if start_utc is not None and after_utc < start_utc:
        if kind == "interval":
            # Validate parameters cleanly even before returning starts_at.
            _compute_raw_slot(kind, interval_seconds, cron_expr, tz, start_utc)
            slot = start_utc
        else:
            slot = _compute_raw_slot(
                kind, interval_seconds, cron_expr, tz, start_utc - timedelta(microseconds=1)
            )
    else:
        slot = _compute_raw_slot(kind, interval_seconds, cron_expr, tz, after_utc)

    if (
        quiet_policy == "defer"
        and quiet_start
        and quiet_end
        and cron.is_in_quiet_window(slot, tz, quiet_start, quiet_end)
    ):
        slot = cron.defer_past_quiet_window(slot, tz, quiet_start, quiet_end)
    return slot


def compute_wake_time(schedule_id: UUID, slot_at: datetime, jitter_seconds: int) -> datetime:
    offset = cron.deterministic_jitter_seconds(schedule_id, slot_at, jitter_seconds)
    return slot_at + timedelta(seconds=offset)


def compute_next_run(
    kind: str,
    interval_seconds: int | None,
    cron_expr: str | None,
    after: datetime,
    *,
    tz: str = "UTC",
) -> datetime:
    return _compute_raw_slot(kind, interval_seconds, cron_expr, tz, after)


def preview_runs(
    *,
    kind: str,
    interval_seconds: int | None,
    cron_expr: str | None,
    tz: str = "UTC",
    jitter_seconds: int = 0,
    starts_at: datetime | None = None,
    ends_at: datetime | None = None,
    quiet_window_start: str | None = None,
    quiet_window_end: str | None = None,
    quiet_window_policy: str = "skip",
    count: int = 5,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Preview the next N scheduled slots and local representations without touching the DB."""
    clean_tz, qs, qe = _validate_tz_and_window(tz, quiet_window_start, quiet_window_end)
    tzinfo_obj = cron.resolve_timezone(clean_tz)
    cur = _aware_utc(now) or utcnow()
    end_utc = _aware_utc(ends_at)
    preview_id = new_id()
    upcoming: list[dict[str, Any]] = []
    attempts = 0
    while len(upcoming) < count and attempts < count * 10:
        attempts += 1
        slot = compute_next_slot(
            kind,
            interval_seconds,
            cron_expr,
            clean_tz,
            cur,
            starts_at=starts_at,
            quiet_start=qs,
            quiet_end=qe,
            quiet_policy=quiet_window_policy,
        )
        if end_utc is not None and slot > end_utc:
            break
        cur = slot
        if (
            quiet_window_policy == "skip"
            and qs
            and qe
            and cron.is_in_quiet_window(slot, clean_tz, qs, qe)
        ):
            continue
        run_at = compute_wake_time(preview_id, slot, jitter_seconds)
        upcoming.append(
            {
                "scheduled_for": slot.isoformat(),
                "run_at": run_at.isoformat(),
                "local_time": slot.astimezone(tzinfo_obj).isoformat(),
            }
        )
    return upcoming


def _build_template_context(schedule: JobSchedule, slot_at: datetime) -> dict[str, str]:
    tzinfo_obj = cron.resolve_timezone(schedule.timezone or "UTC")
    slot_utc = _aware_utc(slot_at) or utcnow()
    local_dt = slot_utc.astimezone(tzinfo_obj)
    return {
        "scheduled_for": slot_utc.isoformat(),
        "scheduled_date": slot_utc.strftime("%Y-%m-%d"),
        "local_datetime": local_dt.isoformat(),
        "local_date": local_dt.strftime("%Y-%m-%d"),
        "previous_run_at": schedule.last_run_at.isoformat() if schedule.last_run_at else "",
        "run_number": str((schedule.run_count or 0) + 1),
        "schedule_id": str(schedule.id),
        "schedule_name": schedule.name,
        "timezone": schedule.timezone or "UTC",
    }


def _render_str(text: str, ctx: dict[str, str]) -> str:
    if "{{" not in text:
        return text
    out = text
    for key, val in ctx.items():
        token = "{{" + key + "}}"
        if token in out:
            out = out.replace(token, val)
    return out


def _render_value(value: Any, ctx: dict[str, str]) -> Any:
    if isinstance(value, str):
        return _render_str(value, ctx)
    if isinstance(value, list):
        return [_render_value(item, ctx) for item in value]
    if isinstance(value, dict):
        return {k: _render_value(v, ctx) for k, v in value.items()}
    return value


def _validate_urls_with_templates(urls: list[str]) -> list[str]:
    stripped = [u.strip() for u in urls if u and u.strip()]
    if not stripped:
        raise ApiError(ErrorCode.invalid_request, "Give at least one endpoint URL.")
    now = utcnow()
    sample_ctx = {
        "scheduled_for": now.isoformat(),
        "scheduled_date": now.strftime("%Y-%m-%d"),
        "local_datetime": now.isoformat(),
        "local_date": now.strftime("%Y-%m-%d"),
        "previous_run_at": now.isoformat(),
        "run_number": "1",
        "schedule_id": "00000000-0000-0000-0000-000000000000",
        "schedule_name": "schedule",
        "timezone": "UTC",
    }
    rendered = [_render_str(u, sample_ctx) for u in stripped]
    jobs.clean_urls(rendered)
    return list(dict.fromkeys(stripped))


def _resolve_overlap_policy(
    overlap_policy: str | None, allow_concurrent: bool | None
) -> tuple[str, bool]:
    if overlap_policy is not None:
        if overlap_policy not in OVERLAP_POLICIES:
            raise ApiError(
                ErrorCode.invalid_request, f"Unsupported overlap_policy: {overlap_policy}"
            )
        return overlap_policy, overlap_policy == "allow"
    if allow_concurrent is not None:
        return ("allow" if allow_concurrent else "skip"), bool(allow_concurrent)
    return "skip", False


def _validate_bounds(
    starts_at: datetime | None,
    ends_at: datetime | None,
    max_runs: int | None,
    jitter_seconds: int,
    misfire_policy: str,
    misfire_grace_seconds: int | None,
    max_consecutive_failures: int | None,
    quiet_window_policy: str,
) -> tuple[datetime | None, datetime | None]:
    s_utc = _aware_utc(starts_at)
    e_utc = _aware_utc(ends_at)
    if s_utc is not None and e_utc is not None and e_utc <= s_utc:
        raise ApiError(ErrorCode.invalid_request, "ends_at must be after starts_at.")
    if max_runs is not None and max_runs < 1:
        raise ApiError(ErrorCode.invalid_request, "max_runs must be at least 1.")
    if jitter_seconds < 0 or jitter_seconds > 3600:
        raise ApiError(ErrorCode.invalid_request, "jitter_seconds must be between 0 and 3600.")
    if misfire_policy not in MISFIRE_POLICIES:
        raise ApiError(ErrorCode.invalid_request, f"Unsupported misfire_policy: {misfire_policy}")
    if misfire_grace_seconds is not None and misfire_grace_seconds < 1:
        raise ApiError(ErrorCode.invalid_request, "misfire_grace_seconds must be >= 1.")
    if max_consecutive_failures is not None and max_consecutive_failures < 1:
        raise ApiError(ErrorCode.invalid_request, "max_consecutive_failures must be >= 1.")
    if quiet_window_policy not in QUIET_POLICIES:
        raise ApiError(
            ErrorCode.invalid_request, f"Unsupported quiet_window_policy: {quiet_window_policy}"
        )
    return s_utc, e_utc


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
    timezone_name: str = "UTC",
    jitter_seconds: int = 0,
    starts_at: datetime | None = None,
    ends_at: datetime | None = None,
    max_runs: int | None = None,
    quiet_window_start: str | None = None,
    quiet_window_end: str | None = None,
    quiet_window_policy: Literal["skip", "defer"] = "skip",
    parameters: dict[str, Any] | None = None,
    allow_concurrent: bool | None = None,
    overlap_policy: str | None = None,
    misfire_policy: Literal["skip", "run_once", "catchup"] = "run_once",
    misfire_grace_seconds: int | None = None,
    max_consecutive_failures: int | None = None,
    enabled: bool = True,
    on_complete_export_format: str | None = None,
    on_complete_storage_target_id: UUID | None = None,
    on_complete_webhook_url: str | None = None,
    on_complete_webhook_secret: str | None = None,
    on_complete_changed_only: bool = False,
    on_complete_unwrap_json: bool = False,
    target_tags: list[str] | None = None,
    fanout_mode: str | None = None,
) -> JobSchedule:
    source = await get_owned(session, Source, org_id, source_id)
    if source.archived_at is not None:
        raise ApiError(ErrorCode.conflict, "The source is archived.")
    try:
        resolved_tags = (
            list(source.target_tags or [])
            if target_tags is None
            else tags.normalize_tags(target_tags)
        )
        resolved_fanout = (
            source.fanout_mode or "any_one"
            if fanout_mode is None
            else tags.normalize_fanout_mode(fanout_mode)
        )
    except ValueError as exc:
        raise ApiError(ErrorCode.invalid_request, str(exc)) from None
    clean_name = name.strip()
    if not clean_name:
        raise ApiError(ErrorCode.invalid_request, "Schedule name cannot be empty.")
    cleaned_urls = _validate_urls_with_templates(urls)
    clean_tz, qs, qe = _validate_tz_and_window(timezone_name, quiet_window_start, quiet_window_end)
    eff_overlap, eff_concurrent = _resolve_overlap_policy(overlap_policy, allow_concurrent)
    s_utc, e_utc = _validate_bounds(
        starts_at,
        ends_at,
        max_runs,
        jitter_seconds,
        misfire_policy,
        misfire_grace_seconds,
        max_consecutive_failures,
        quiet_window_policy,
    )
    clean_webhook = await sinks.validate_sink_fields(
        session,
        state,
        org_id,
        fmt=on_complete_export_format,
        storage_target_id=on_complete_storage_target_id,
        webhook_url=on_complete_webhook_url,
    )
    now = utcnow()
    sched_id = new_id()
    next_slot = compute_next_slot(
        kind,
        interval_seconds,
        cron_expr,
        clean_tz,
        now,
        starts_at=s_utc,
        quiet_start=qs,
        quiet_end=qe,
        quiet_policy=quiet_window_policy,
    )
    next_run = compute_wake_time(sched_id, next_slot, jitter_seconds)
    row = JobSchedule(
        id=sched_id,
        org_id=org_id,
        source_id=source_id,
        name=clean_name,
        enabled=enabled,
        kind=kind,
        interval_seconds=interval_seconds if kind == "interval" else None,
        cron_expr=cron_expr.strip() if (kind == "cron" and cron_expr) else None,
        timezone=clean_tz,
        jitter_seconds=jitter_seconds,
        starts_at=s_utc,
        ends_at=e_utc,
        max_runs=max_runs,
        quiet_window_start=qs,
        quiet_window_end=qe,
        quiet_window_policy=quiet_window_policy,
        urls=cleaned_urls,
        parameters=dict(parameters or {}),
        allow_concurrent=eff_concurrent,
        overlap_policy=eff_overlap,
        misfire_policy=misfire_policy,
        misfire_grace_seconds=misfire_grace_seconds,
        max_consecutive_failures=max_consecutive_failures,
        on_complete_export_format=on_complete_export_format,
        on_complete_storage_target_id=on_complete_storage_target_id,
        on_complete_webhook_url=clean_webhook,
        on_complete_webhook_secret_ciphertext=(
            state.keys.encrypt_secret(on_complete_webhook_secret)
            if on_complete_webhook_secret
            else None
        ),
        on_complete_changed_only=on_complete_changed_only,
        on_complete_unwrap_json=on_complete_unwrap_json,
        target_tags=resolved_tags,
        fanout_mode=resolved_fanout,
        next_slot_at=next_slot,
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
    timezone_name: str | None = None,
    jitter_seconds: int | None = None,
    starts_at: datetime | None = None,
    ends_at: datetime | None = None,
    max_runs: int | None = None,
    quiet_window_start: str | None = None,
    quiet_window_end: str | None = None,
    quiet_window_policy: str | None = None,
    urls: list[str] | None = None,
    parameters: dict[str, Any] | None = None,
    allow_concurrent: bool | None = None,
    overlap_policy: str | None = None,
    misfire_policy: str | None = None,
    misfire_grace_seconds: int | None = None,
    max_consecutive_failures: int | None = None,
    on_complete_export_format: str | None = None,
    on_complete_storage_target_id: UUID | None = None,
    on_complete_webhook_url: str | None = None,
    on_complete_webhook_secret: str | None = None,
    on_complete_changed_only: bool | None = None,
    on_complete_unwrap_json: bool | None = None,
    target_tags: list[str] | None = None,
    fanout_mode: str | None = None,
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
        if enabled:
            row.paused_reason = None
            row.consecutive_failures = 0
    if urls is not None:
        row.urls = _validate_urls_with_templates(urls)
    if parameters is not None:
        row.parameters = dict(parameters)
    if "overlap_policy" in fs or "allow_concurrent" in fs:
        eff_overlap, eff_concurrent = _resolve_overlap_policy(
            overlap_policy if "overlap_policy" in fs else None,
            allow_concurrent if "allow_concurrent" in fs else None,
        )
        row.overlap_policy = eff_overlap
        row.allow_concurrent = eff_concurrent
    if "jitter_seconds" in fs and jitter_seconds is not None:
        row.jitter_seconds = jitter_seconds
    if "starts_at" in fs:
        row.starts_at = _aware_utc(starts_at)
    if "ends_at" in fs:
        row.ends_at = _aware_utc(ends_at)
    if "max_runs" in fs:
        row.max_runs = max_runs
    if "misfire_policy" in fs and misfire_policy is not None:
        row.misfire_policy = misfire_policy
    if "misfire_grace_seconds" in fs:
        row.misfire_grace_seconds = misfire_grace_seconds
    if "max_consecutive_failures" in fs:
        row.max_consecutive_failures = max_consecutive_failures
    if "quiet_window_policy" in fs and quiet_window_policy is not None:
        row.quiet_window_policy = quiet_window_policy
    if "timezone" in fs or "quiet_window_start" in fs or "quiet_window_end" in fs:
        tz_val = timezone_name if "timezone" in fs and timezone_name is not None else row.timezone
        qs_val = quiet_window_start if "quiet_window_start" in fs else row.quiet_window_start
        qe_val = quiet_window_end if "quiet_window_end" in fs else row.quiet_window_end
        clean_tz, qs, qe = _validate_tz_and_window(tz_val, qs_val, qe_val)
        row.timezone = clean_tz
        row.quiet_window_start = qs
        row.quiet_window_end = qe
    _validate_bounds(
        row.starts_at,
        row.ends_at,
        row.max_runs,
        row.jitter_seconds,
        row.misfire_policy,
        row.misfire_grace_seconds,
        row.max_consecutive_failures,
        row.quiet_window_policy,
    )

    if "on_complete_export_format" in fs:
        row.on_complete_export_format = on_complete_export_format
    if "on_complete_changed_only" in fs and on_complete_changed_only is not None:
        row.on_complete_changed_only = on_complete_changed_only
    if "on_complete_unwrap_json" in fs and on_complete_unwrap_json is not None:
        row.on_complete_unwrap_json = on_complete_unwrap_json
    if "target_tags" in fs:
        try:
            row.target_tags = tags.normalize_tags(target_tags)
        except ValueError as exc:
            raise ApiError(ErrorCode.invalid_request, str(exc)) from None
    if "fanout_mode" in fs and fanout_mode is not None:
        try:
            row.fanout_mode = tags.normalize_fanout_mode(fanout_mode)
        except ValueError as exc:
            raise ApiError(ErrorCode.invalid_request, str(exc)) from None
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
    row.on_complete_webhook_url = await sinks.validate_sink_fields(
        session,
        state,
        row.org_id,
        fmt=row.on_complete_export_format,
        storage_target_id=row.on_complete_storage_target_id,
        webhook_url=row.on_complete_webhook_url,
    )

    recompute = bool(
        fs
        & {
            "kind",
            "interval_seconds",
            "cron_expr",
            "timezone",
            "jitter_seconds",
            "starts_at",
            "quiet_window_start",
            "quiet_window_end",
            "quiet_window_policy",
        }
    )
    if kind is not None:
        row.kind = kind
    if interval_seconds is not None:
        row.interval_seconds = interval_seconds
    if cron_expr is not None:
        row.cron_expr = cron_expr.strip()
    now = utcnow()
    if recompute or (enabled is True and row.next_run_at <= now):
        slot = compute_next_slot(
            row.kind,
            row.interval_seconds,
            row.cron_expr,
            row.timezone,
            now,
            starts_at=row.starts_at,
            quiet_start=row.quiet_window_start,
            quiet_end=row.quiet_window_end,
            quiet_policy=row.quiet_window_policy,
        )
        row.next_slot_at = slot
        row.next_run_at = compute_wake_time(row.id, slot, row.jitter_seconds)
    return row


def _record_run(
    session: AsyncSession,
    schedule: JobSchedule,
    *,
    scheduled_for: datetime,
    triggered_at: datetime,
    trigger_kind: str,
    outcome: str,
    job_id: UUID | None = None,
    skip_reason: str | None = None,
    resolved_parameters: dict[str, Any] | None = None,
    error: str | None = None,
) -> ScheduleRun:
    drift_ms = max(0, int((triggered_at - scheduled_for).total_seconds() * 1000))
    run = ScheduleRun(
        org_id=schedule.org_id,
        schedule_id=schedule.id,
        job_id=job_id,
        scheduled_for=scheduled_for,
        triggered_at=triggered_at,
        trigger_kind=trigger_kind,
        outcome=outcome,
        skip_reason=skip_reason,
        drift_ms=drift_ms,
        resolved_parameters=dict(resolved_parameters or {}),
        error=error,
    )
    session.add(run)
    return run


async def _active_jobs(session: AsyncSession, schedule: JobSchedule) -> list[Job]:
    return list(
        await session.scalars(
            owned(Job, schedule.org_id)
            .where(Job.schedule_id == schedule.id, Job.status.in_(ACTIVE_JOB_STATUSES))
            .order_by(Job.created_at)
        )
    )


def _advance_slot(schedule: JobSchedule, from_slot: datetime) -> datetime:
    nxt = compute_next_slot(
        schedule.kind,
        schedule.interval_seconds,
        schedule.cron_expr,
        schedule.timezone or "UTC",
        from_slot,
        starts_at=schedule.starts_at,
        quiet_start=schedule.quiet_window_start,
        quiet_end=schedule.quiet_window_end,
        quiet_policy=schedule.quiet_window_policy,
    )
    schedule.next_slot_at = nxt
    schedule.next_run_at = compute_wake_time(schedule.id, nxt, schedule.jitter_seconds or 0)
    return nxt


async def _launch_job_for_slot(
    session: AsyncSession,
    schedule: JobSchedule,
    *,
    slot_at: datetime,
    now: datetime,
    trigger_kind: str,
    user_id: UUID | None,
    advance: bool,
    result: DuePassResult | None = None,
) -> Job:
    ctx = _build_template_context(schedule, slot_at)
    rendered_urls = [_render_str(u, ctx) for u in (schedule.urls or [])]
    rendered_params = _render_value(dict(schedule.parameters or {}), ctx)

    job = await jobs.create(
        session,
        schedule.org_id,
        user_id,
        schedule.source_id,
        rendered_urls,
        start=True,
        parameters=rendered_params,
        schedule_id=schedule.id,
        on_complete_export_format=schedule.on_complete_export_format,
        on_complete_storage_target_id=schedule.on_complete_storage_target_id,
        on_complete_webhook_url=schedule.on_complete_webhook_url,
        on_complete_webhook_secret_ciphertext=schedule.on_complete_webhook_secret_ciphertext,
        on_complete_changed_only=schedule.on_complete_changed_only,
        on_complete_unwrap_json=schedule.on_complete_unwrap_json,
        target_tags=list(schedule.target_tags or []),
        fanout_mode=schedule.fanout_mode or "any_one",
    )
    schedule.last_run_at = now
    schedule.last_job_id = job.id
    schedule.run_count = (schedule.run_count or 0) + 1
    schedule.last_status = job.status
    schedule.last_error = None

    _record_run(
        session,
        schedule,
        scheduled_for=slot_at,
        triggered_at=now,
        trigger_kind=trigger_kind,
        outcome="triggered",
        job_id=job.id,
        resolved_parameters=rendered_params,
    )
    if advance:
        _advance_slot(schedule, slot_at)

    # Check if hitting max_runs or ends_at after this launch should auto-complete schedule.
    if schedule.max_runs is not None and schedule.run_count >= schedule.max_runs:
        schedule.enabled = False
        schedule.paused_reason = "max_runs_reached"
    elif (
        schedule.ends_at is not None
        and (schedule.next_slot_at or schedule.next_run_at) > schedule.ends_at
    ):
        schedule.enabled = False
        schedule.paused_reason = "ended"

    trail.record(
        session,
        schedule.org_id,
        "schedule_triggered",
        actor_type="user" if user_id else "system",
        actor_id=user_id,
        object_type="schedule",
        object_id=schedule.id,
        job_id=str(job.id),
        trigger_kind=trigger_kind,
    )
    if result is not None:
        result.jobs.append(job)
        result.schedule_ids_touched.add((schedule.org_id, schedule.id))
    return job


async def _handle_skip(
    session: AsyncSession,
    schedule: JobSchedule,
    *,
    slot_at: datetime,
    now: datetime,
    trigger_kind: str,
    reason: str,
    advance: bool,
    result: DuePassResult | None,
) -> None:
    _record_run(
        session,
        schedule,
        scheduled_for=slot_at,
        triggered_at=now,
        trigger_kind=trigger_kind,
        outcome="skipped",
        skip_reason=reason,
    )
    schedule.last_status = "skipped"
    if advance:
        _advance_slot(schedule, slot_at)
    trail.record(
        session,
        schedule.org_id,
        "schedule_skipped",
        object_type="schedule",
        object_id=schedule.id,
        reason=reason,
    )
    if result is not None:
        result.schedule_ids_touched.add((schedule.org_id, schedule.id))
        result.alerts_to_emit.append(
            (
                schedule.org_id,
                "schedule_skipped",
                {
                    "schedule_id": str(schedule.id),
                    "schedule_name": schedule.name,
                    "source_id": str(schedule.source_id),
                    "reason": reason,
                    "scheduled_for": slot_at.isoformat(),
                },
                schedule.source_id,
            )
        )


def _collect_due_slots(schedule: JobSchedule, now: datetime) -> list[datetime]:
    """Collect canonical slots <= now that are eligible considering jitter and intervals."""
    tz = schedule.timezone or "UTC"
    slot = _aware_utc(schedule.next_slot_at) or _aware_utc(schedule.next_run_at)
    assert slot is not None
    wake = compute_wake_time(schedule.id, slot, schedule.jitter_seconds or 0)
    if wake > now:
        return []

    slots = [slot]
    cur = slot
    # Collect up to 250 missed intervals; for long outages skip intermediate slots for non-catchup.
    if schedule.kind == "interval" and schedule.interval_seconds:
        step = timedelta(seconds=schedule.interval_seconds)
        elapsed_steps = int((now - cur) // step)
        if elapsed_steps > 250 and schedule.misfire_policy != "catchup":
            cur = cur + step * elapsed_steps
            slots = [cur]
        elif elapsed_steps > MAX_CATCHUP_PER_PASS and schedule.misfire_policy == "catchup":
            # Keep the most recent catchup slots without spinning across millions of seconds.
            cur = cur + step * (elapsed_steps - MAX_CATCHUP_PER_PASS + 1)
            slots = [cur]
    for _ in range(250):
        nxt = compute_next_slot(
            schedule.kind,
            schedule.interval_seconds,
            schedule.cron_expr,
            tz,
            cur,
            starts_at=schedule.starts_at,
            quiet_start=schedule.quiet_window_start,
            quiet_end=schedule.quiet_window_end,
            quiet_policy=schedule.quiet_window_policy,
        )
        nxt_wake = compute_wake_time(schedule.id, nxt, schedule.jitter_seconds or 0)
        if nxt_wake > now:
            break
        slots.append(nxt)
        cur = nxt
    return slots


async def _run_slot(
    session: AsyncSession,
    schedule: JobSchedule,
    *,
    slot_at: datetime,
    now: datetime,
    trigger_kind: str,
    result: DuePassResult,
) -> Job | None:
    if schedule.ends_at is not None and slot_at > schedule.ends_at:
        schedule.enabled = False
        schedule.paused_reason = "ended"
        result.schedule_ids_touched.add((schedule.org_id, schedule.id))
        return None
    if schedule.max_runs is not None and (schedule.run_count or 0) >= schedule.max_runs:
        schedule.enabled = False
        schedule.paused_reason = "max_runs_reached"
        result.schedule_ids_touched.add((schedule.org_id, schedule.id))
        return None

    tz = schedule.timezone or "UTC"
    if (
        schedule.quiet_window_policy == "skip"
        and schedule.quiet_window_start
        and schedule.quiet_window_end
        and cron.is_in_quiet_window(
            slot_at, tz, schedule.quiet_window_start, schedule.quiet_window_end
        )
    ):
        await _handle_skip(
            session,
            schedule,
            slot_at=slot_at,
            now=now,
            trigger_kind=trigger_kind,
            reason="quiet_window",
            advance=True,
            result=result,
        )
        return None

    source = await get_owned(session, Source, schedule.org_id, schedule.source_id)
    if source.archived_at is not None or source.instruction is None:
        await _handle_skip(
            session,
            schedule,
            slot_at=slot_at,
            now=now,
            trigger_kind=trigger_kind,
            reason="source_archived_or_unbundled",
            advance=True,
            result=result,
        )
        return None

    if schedule.misfire_grace_seconds is not None:
        late_s = (now - slot_at).total_seconds()
        if late_s > schedule.misfire_grace_seconds and schedule.misfire_policy in (
            "skip",
            "run_once",
        ):
            await _handle_skip(
                session,
                schedule,
                slot_at=slot_at,
                now=now,
                trigger_kind=trigger_kind,
                reason="misfire_skipped",
                advance=True,
                result=result,
            )
            return None

    active = await _active_jobs(session, schedule)
    policy = schedule.overlap_policy or ("allow" if schedule.allow_concurrent else "skip")
    if active and policy != "allow":
        if policy == "skip":
            await _handle_skip(
                session,
                schedule,
                slot_at=slot_at,
                now=now,
                trigger_kind=trigger_kind,
                reason="overlap_skipped",
                advance=True,
                result=result,
            )
            return None
        if policy == "queue":
            schedule.queued_runs = min((schedule.queued_runs or 0) + 1, 5)
            _advance_slot(schedule, slot_at)
            trail.record(
                session,
                schedule.org_id,
                "schedule_queued",
                object_type="schedule",
                object_id=schedule.id,
                queued_runs=schedule.queued_runs,
            )
            result.schedule_ids_touched.add((schedule.org_id, schedule.id))
            return None
        if policy == "cancel_previous":
            actor = schedule.created_by_user_id or active[0].requested_by_user_id
            for prev_job in active:
                if actor is not None:
                    cmds = await jobs.abort(session, prev_job, actor)
                    result.commands.extend(cmds)
                else:
                    prev_job.status = JobStatus.aborted.value
                    prev_job.finished_at = now

    return await _launch_job_for_slot(
        session,
        schedule,
        slot_at=slot_at,
        now=now,
        trigger_kind=trigger_kind,
        user_id=None,
        advance=True,
        result=result,
    )


async def trigger_schedule(
    session: AsyncSession,
    schedule: JobSchedule,
    now: datetime,
    *,
    user_id: UUID | None = None,
    force: bool = False,
) -> Job | None:
    """Trigger one schedule pass or force a manual run immediately."""
    now_utc = _aware_utc(now) or utcnow()
    if force:
        source = await get_owned(session, Source, schedule.org_id, schedule.source_id)
        if source.archived_at is not None or source.instruction is None:
            raise ApiError(ErrorCode.conflict, "Source is archived or has no script.")
        advance = schedule.next_run_at <= now_utc
        job = await _launch_job_for_slot(
            session,
            schedule,
            slot_at=now_utc,
            now=now_utc,
            trigger_kind="manual",
            user_id=user_id,
            advance=advance,
        )
        return job

    pass_res = DuePassResult()
    return await _run_slot(
        session,
        schedule,
        slot_at=_aware_utc(schedule.next_slot_at) or _aware_utc(schedule.next_run_at) or now_utc,
        now=now_utc,
        trigger_kind="scheduled",
        result=pass_res,
    )


async def run_due_schedules(
    session: AsyncSession,
    now: datetime,
    state: AppState | None = None,
) -> DuePassResult:
    """Execute due schedules and drain queued overlap runs when Pro+ licensed."""
    now_utc = _aware_utc(now) or utcnow()
    result = DuePassResult()

    if state is not None:
        ent = await current_entitlements(session, state.config, now=now_utc)
        if not ent.features.scheduled_jobs:
            return result

    # 1) Drain queued runs whose prior overlapping job has now finished.
    queued = list(
        await session.scalars(
            select(JobSchedule)
            .where(JobSchedule.enabled.is_(True), JobSchedule.queued_runs > 0)
            .order_by(JobSchedule.next_run_at, JobSchedule.id)
            .with_for_update(skip_locked=True)
        )
    )
    for sched in queued:
        if await _active_jobs(session, sched):
            continue
        source = await get_owned(session, Source, sched.org_id, sched.source_id)
        if source.archived_at is not None or source.instruction is None:
            sched.queued_runs = 0
            continue
        sched.queued_runs -= 1
        await _launch_job_for_slot(
            session,
            sched,
            slot_at=now_utc,
            now=now_utc,
            trigger_kind="queued",
            user_id=None,
            advance=False,
            result=result,
        )

    # 2) Evaluate due schedules (respecting misfire, quiet window, bounds, and overlap).
    due = list(
        await session.scalars(
            select(JobSchedule)
            .where(JobSchedule.enabled.is_(True), JobSchedule.next_run_at <= now_utc)
            .order_by(JobSchedule.next_run_at, JobSchedule.id)
            .with_for_update(skip_locked=True)
        )
    )
    for sched in due:
        if sched.starts_at is not None and now_utc < _aware_utc(sched.starts_at):
            continue
        due_slots = _collect_due_slots(sched, now_utc)
        if not due_slots:
            continue

        if sched.misfire_policy == "catchup":
            batch = due_slots[-MAX_CATCHUP_PER_PASS:]
            # If slots before the capped window exist, advance past them cleanly first.
            if len(due_slots) > MAX_CATCHUP_PER_PASS:
                for skipped_slot in due_slots[:-MAX_CATCHUP_PER_PASS]:
                    _advance_slot(sched, skipped_slot)
            for idx, slot in enumerate(batch):
                if not sched.enabled:
                    break
                kind = "catchup" if idx < len(batch) - 1 else "scheduled"
                await _run_slot(
                    session,
                    sched,
                    slot_at=slot,
                    now=now_utc,
                    trigger_kind=kind,
                    result=result,
                )
        else:
            # For 'run_once' or 'skip', coalesce missed slots before the latest due slot.
            for missed in due_slots[:-1]:
                if sched.misfire_policy == "skip":
                    await _handle_skip(
                        session,
                        sched,
                        slot_at=missed,
                        now=now_utc,
                        trigger_kind="scheduled",
                        reason="misfire_skipped",
                        advance=True,
                        result=result,
                    )
                else:
                    _advance_slot(sched, missed)
            if sched.enabled:
                await _run_slot(
                    session,
                    sched,
                    slot_at=due_slots[-1],
                    now=now_utc,
                    trigger_kind="scheduled",
                    result=result,
                )
    return result


async def on_job_finished(session: AsyncSession, job: Job, status: str) -> dict[str, Any] | None:
    """Update ScheduleRun outcome, consecutive failure circuit breaker, and alert metadata."""
    if job.schedule_id is None:
        return None
    now_utc = utcnow()
    sched = await session.get(JobSchedule, job.schedule_id)
    run = await session.scalar(
        owned(ScheduleRun, job.org_id).where(ScheduleRun.job_id == job.id).limit(1)
    )
    failed = status != JobStatus.aborted.value and (
        job.total_failed_urls > 0
        or job.last_error is not None
        or (job.total_pages == 0 and status != JobStatus.completed.value)
    )
    outcome = "failed" if (job.total_pages == 0 and failed) else status
    if run is not None:
        run.finished_at = now_utc
        run.outcome = outcome
        run.error = job.last_error

    if sched is None:
        return None

    sched.last_status = outcome
    sched.last_error = job.last_error
    alert_event: dict[str, Any] | None = None
    if status == JobStatus.completed.value and not failed:
        sched.consecutive_failures = 0
    elif failed:
        sched.consecutive_failures = (sched.consecutive_failures or 0) + 1
        alert_event = {
            "org_id": sched.org_id,
            "source_id": sched.source_id,
            "event_type": "schedule_failed",
            "data": {
                "schedule_id": str(sched.id),
                "schedule_name": sched.name,
                "source_id": str(sched.source_id),
                "job_id": str(job.id),
                "consecutive_failures": sched.consecutive_failures,
                "error": job.last_error or f"{job.total_failed_urls} failed URL(s)",
            },
        }
        if (
            sched.max_consecutive_failures is not None
            and sched.consecutive_failures >= sched.max_consecutive_failures
            and sched.enabled
        ):
            sched.enabled = False
            sched.paused_reason = "consecutive_failures"
            trail.record(
                session,
                sched.org_id,
                "schedule_paused",
                object_type="schedule",
                object_id=sched.id,
                reason="consecutive_failures",
                consecutive_failures=sched.consecutive_failures,
            )
            alert_event = {
                "org_id": sched.org_id,
                "source_id": sched.source_id,
                "event_type": "schedule_paused",
                "data": {
                    "schedule_id": str(sched.id),
                    "schedule_name": sched.name,
                    "source_id": str(sched.source_id),
                    "job_id": str(job.id),
                    "reason": "consecutive_failures",
                    "consecutive_failures": sched.consecutive_failures,
                },
            }
    return alert_event
