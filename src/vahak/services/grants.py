"""Granting an attempt: one write transaction that reserves a polite rate slot."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from vahak.api.errors import ApiError
from vahak.config import Config
from vahak.models import Attempt, Bundle, Device, Job, JobTarget, Source
from vahak.services import rate_limits, tags
from vahak.services.access import get_owned, owned
from vahak.services.rate_limits import SLOT_LIFE, RateMemory
from vahak.services.source_state import source_rules, wire_rules
from vahak.services.urls import host_of
from vahak_protocol.common import BlockPolicy
from vahak_protocol.errors import ErrorCode
from vahak_protocol.jobs import Grant, GrantAttempt, GrantJob, GrantSource, NextAttemptRequest
from vahak_protocol.sandbox import BundleRef

IDLE_RETRY_MS = 5000
CANDIDATES = 500


@dataclass(frozen=True)
class NoGrant:
    retry_after_ms: int


@dataclass(frozen=True)
class Granted:
    grant: Grant
    org_id: UUID
    new_source_id: UUID | None = None  # set when the device moved to another source


def _sandbox_unavailable(device: Device) -> ApiError:
    return ApiError(
        ErrorCode.sandbox_unavailable,
        "This device has no working sandbox, so it cannot take this job.",
        details={"sandbox_status": device.sandbox_status},
    )


def _ms(delta: timedelta) -> int:
    return max(0, int(delta.total_seconds() * 1000))


async def _build(
    session: AsyncSession,
    attempt: Attempt,
    job: Job,
    target: JobTarget,
    now: datetime,
    resumed: bool,
) -> Grant:
    source = await get_owned(session, Source, job.org_id, job.source_id)
    scheduled = attempt.scheduled_start_at or attempt.started_at
    return Grant(
        attempt=GrantAttempt(id=attempt.id, number=attempt.number, retry_of=attempt.retry_of),
        job=GrantJob(id=job.id, instruction_version=job.instruction_version),
        endpoint=target.url,
        required_tag=target.required_tag or None,
        source=GrantSource(id=source.id, name=source.name, base_url=source.base_url),
        # A reference is small, so every grant carries it and a restarted Vahan needs no memory.
        instruction=BundleRef.model_validate(job.instruction) if job.instruction else None,
        rate_rules=wire_rules(await source_rules(session, job.org_id, source.id)),
        wait_ms=_ms(scheduled - now),
        valid_for_ms=_ms(attempt.started_at + SLOT_LIFE - now),
        resumed=resumed,
    )


async def _resume(
    session: AsyncSession,
    memory: RateMemory,
    device: Device,
    attempt: Attempt,
    egress: str,
    now: datetime,
    sandbox_ok: bool,
) -> Granted | NoGrant:
    """The device already holds an attempt: return it and count nothing."""
    job = await get_owned(session, Job, device.org_id, attempt.job_id)
    target = await get_owned(session, JobTarget, device.org_id, attempt.target_id)
    if job.instruction is not None and not sandbox_ok:
        raise _sandbox_unavailable(device)
    if attempt.started_at + SLOT_LIFE <= now or attempt.egress_ip != egress:
        # Its slot ran out, or the device changed network. Reserve a new one first.
        host = host_of(target.url)
        rules = rate_limits.effective(
            await source_rules(session, device.org_id, job.source_id),
            host,
            await rate_limits.crawl_delay_ms(session, memory, host, egress, now),
        )
        others = await rate_limits.live_hosts(session, egress, now)
        decision = await rate_limits.decide(session, rules, egress, now, others)
        if decision.start_at is None:
            return NoGrant(decision.retry_after_ms)
        previous = attempt.egress_ip
        attempt.egress_ip = egress
        attempt.started_at = now
        attempt.scheduled_start_at = decision.start_at
        await session.flush()
        await rate_limits.reserve(session, host, egress, decision.start_at, now)
        if previous != egress:
            await rate_limits.refresh_in_flight(session, previous, now)
    return Granted(await _build(session, attempt, job, target, now, True), device.org_id)


async def _drop(session: AsyncSession, attempt: Attempt, now: datetime) -> None:
    """The job was aborted, so an attempt still open is closed and never handed back."""
    target = await get_owned(session, JobTarget, attempt.org_id, attempt.target_id)
    attempt.status, attempt.finished_at, attempt.error = "aborted", now, "job_aborted"
    target.status = "ignored"
    await session.flush()
    await rate_limits.refresh_in_flight(session, attempt.egress_ip, now)


def _device_has_browser(device: Device) -> bool:
    sandbox = (device.capabilities or {}).get("sandbox")
    return bool(sandbox.get("has_browser")) if isinstance(sandbox, dict) else False


async def _filter_capable(session: AsyncSession, device: Device, jobs: list[Job]) -> list[Job]:
    tag_matched = [
        job
        for job in jobs
        if job.fanout_mode == "per_tag"
        or tags.device_matches_target(device.tags, "", job.target_tags, job.fanout_mode)
    ]
    if not tag_matched or _device_has_browser(device):
        return tag_matched
    bundle_ids = {job.bundle_id for job in tag_matched if job.bundle_id is not None}
    if not bundle_ids:
        return tag_matched
    rows = await session.execute(
        select(Bundle.id, Bundle.manifest).where(
            Bundle.org_id == device.org_id, Bundle.id.in_(bundle_ids)
        )
    )
    browser_only = {
        bundle_id
        for bundle_id, manifest in rows
        if isinstance(manifest, dict) and manifest.get("needs_browser")
    }
    return [job for job in tag_matched if job.bundle_id not in browser_only]


async def _candidate_jobs(
    session: AsyncSession,
    device: Device,
    request: NextAttemptRequest,
) -> tuple[list[Job], Job | None]:
    """Assignment: prioritize assigned job; allow fallback when blocked per block_policy."""
    base = owned(Job, device.org_id).where(
        Job.status.in_(("queued", "running")),
        select(JobTarget.id)
        .where(
            JobTarget.org_id == Job.org_id,
            JobTarget.job_id == Job.id,
            JobTarget.status == "pending",
        )
        .exists(),
    )
    base = base.where(Job.instruction.is_not(None))
    if request.job_id:
        await get_owned(session, Job, device.org_id, request.job_id)
        found = await _filter_capable(
            session, device, list(await session.scalars(base.where(Job.id == request.job_id)))
        )
        return found, None
    all_jobs = await _filter_capable(
        session, device, list(await session.scalars(base.order_by(Job.queued_at, Job.id)))
    )
    if device.assigned_job_id:
        assigned = next((j for j in all_jobs if j.id == device.assigned_job_id), None)
        if assigned is not None:
            ordered = [assigned] + [j for j in all_jobs if j.id != assigned.id]
            return ordered, assigned
    return all_jobs, None


async def next_attempt(
    session: AsyncSession,
    config: Config,
    memory: RateMemory,
    device: Device,
    request: NextAttemptRequest,
    egress: str,
    now: datetime,
) -> Granted | NoGrant:
    sandbox_ok = device.sandbox_status == "ok"
    if not sandbox_ok:
        raise _sandbox_unavailable(device)

    last = await session.scalar(
        owned(Attempt, device.org_id)
        .where(Attempt.device_id == device.id)
        .order_by(Attempt.started_at.desc(), Attempt.id.desc())
        .limit(1)
    )
    if request.crawl_delay_s is not None and last is not None:
        previous = await get_owned(session, JobTarget, device.org_id, last.target_id)
        await rate_limits.set_crawl_delay(
            session, memory, host_of(previous.url), last.egress_ip, request.crawl_delay_s, now
        )

    running = await session.scalar(
        owned(Attempt, device.org_id).where(
            Attempt.device_id == device.id, Attempt.status == "running"
        )
    )
    if running is not None:
        held = await get_owned(session, Job, device.org_id, running.job_id)
        if held.status == "aborted":
            await _drop(session, running, now)
        elif device.paused:
            return NoGrant(IDLE_RETRY_MS)
        else:
            return await _resume(session, memory, device, running, egress, now, sandbox_ok)

    if device.paused:
        return NoGrant(IDLE_RETRY_MS)

    jobs, assigned = await _candidate_jobs(session, device, request)
    assigned_source = (
        await get_owned(session, Source, device.org_id, assigned.source_id)
        if assigned is not None
        else None
    )
    in_flight = await rate_limits.live_hosts(session, egress, now)
    retry_after: list[int] = []
    for job in jobs:
        if (
            assigned is not None
            and assigned_source is not None
            and job.id != assigned.id
            and assigned_source.block_policy == BlockPolicy.other_source.value
            and job.source_id == assigned.source_id
        ):
            continue
        rules_rows = await source_rules(session, device.org_id, job.source_id)
        targets = await session.scalars(
            owned(JobTarget, device.org_id)
            .where(JobTarget.job_id == job.id, JobTarget.status == "pending")
            .order_by(JobTarget.created_at, JobTarget.id)
            .limit(CANDIDATES)
        )
        decisions: dict[str, rate_limits.Decision] = {}
        for target in targets:
            if not tags.device_matches_target(
                device.tags, target.required_tag, job.target_tags, job.fanout_mode
            ):
                continue
            host = host_of(target.url)
            if host not in decisions:
                rules = rate_limits.effective(
                    rules_rows,
                    host,
                    await rate_limits.crawl_delay_ms(session, memory, host, egress, now),
                )
                decisions[host] = await rate_limits.decide(session, rules, egress, now, in_flight)
                if decisions[host].start_at is None:
                    retry_after.append(decisions[host].retry_after_ms)
            start_at = decisions[host].start_at
            if start_at is None:
                continue
            claimed = await session.execute(
                update(JobTarget)
                .where(
                    JobTarget.org_id == device.org_id,
                    JobTarget.id == target.id,
                    JobTarget.status == "pending",
                )
                .values(status="running", attempts_made=JobTarget.attempts_made + 1, updated_at=now)
            )
            if claimed.rowcount != 1:
                continue
            return await _create(session, memory, device, job, target, host, egress, start_at, now)
        if assigned is not None and job.id == assigned.id:
            blocked = any(d.reason in ("blocked", "backoff") for d in decisions.values())
            policy = assigned_source.block_policy if assigned_source else BlockPolicy.auto.value
            if not blocked or policy == BlockPolicy.pause.value:
                break
    return NoGrant(min(retry_after) if retry_after else IDLE_RETRY_MS)


async def _create(
    session: AsyncSession,
    memory: RateMemory,
    device: Device,
    job: Job,
    target: JobTarget,
    host: str,
    egress: str,
    start_at: datetime,
    now: datetime,
) -> Granted:
    previous = await session.scalar(
        owned(Attempt, device.org_id)
        .where(Attempt.target_id == target.id)
        .order_by(Attempt.number.desc())
        .limit(1)
    )
    attempt = Attempt(
        org_id=device.org_id,
        job_id=job.id,
        target_id=target.id,
        device_id=device.id,
        number=(previous.number if previous else 0) + 1,
        retry_of=previous.id if previous and previous.status == "lost" else None,
        egress_ip=egress,
        started_at=now,
        scheduled_start_at=start_at,
    )
    session.add(attempt)
    await session.flush()
    await rate_limits.reserve(session, host, egress, start_at, now)

    old_source = None
    if device.assigned_job_id:
        old_source = await session.scalar(
            select(Job.source_id).where(
                Job.org_id == device.org_id, Job.id == device.assigned_job_id
            )
        )
    device.assigned_job_id = job.id
    job.status = "running"
    job.started_at = job.started_at or now
    await session.flush()
    await session.refresh(target)
    return Granted(
        await _build(session, attempt, job, target, now, False),
        device.org_id,
        new_source_id=job.source_id if old_source != job.source_id else None,
    )
