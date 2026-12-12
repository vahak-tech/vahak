"""Attempt results: idempotent, and where politeness signals reach shared state."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vahak.api.errors import not_found
from vahak.models import Attempt, Device, Job, JobTarget, Page, PageCopy, Source
from vahak.services import jobs, rate_limits, trail
from vahak.services.access import get_owned, owned
from vahak.services.rate_limits import RateMemory
from vahak.services.urls import host_of
from vahak_protocol.common import BlockPolicy, JobStatus
from vahak_protocol.jobs import (
    ERROR_BUNDLE_REJECTED,
    ERROR_EXTRA_NAVIGATION,
    ERROR_ROBOTS_UNAVAILABLE,
    ERROR_SANDBOX_UNSAFE,
    MAX_LOG_LINES,
    PREFLIGHT_ERRORS,
    AttemptResultRequest,
    AttemptResultResponse,
    ResultStatus,
    Signal,
)
from vahak_protocol.sync import PageRecord

REFUSALS = (429, 503)
# While robots.txt cannot be read the host waits this long at least, which is also how
# long a Vahan remembers the failure. An endpoint is given up after this many tries.
ROBOTS_WAIT_S = 300
MAX_ROBOTS_TRIES = 3


@dataclass(frozen=True)
class Outcome:
    response: AttemptResultResponse
    job_id: UUID
    source_id: UUID | None = None  # set when the source's state changed
    follow_up_job_id: UUID | None = None
    follow_up_nudge: bool = False
    lost: bool = False  # the caller answers 409 after the page has been committed
    changed_page: dict | None = None
    blocked_host: dict | None = None
    completed_job: dict | None = None


async def _page_of(session: AsyncSession, org_id: UUID, attempt_id: UUID) -> UUID | None:
    page = await session.scalar(owned(Page, org_id).where(Page.attempt_id == attempt_id))
    return page.id if page else None


def _hosts(url: str, final_url: str | None, record: PageRecord | None) -> list[str]:
    """The host that was granted and, after a redirect to another, the one that answered."""
    hosts = [host_of(url)]
    answered_url = final_url or (record.final_url if record else None)
    if answered_url:
        try:
            answered = host_of(answered_url)
        except ValueError:
            return hosts
        if answered and answered not in hosts:
            hosts.append(answered)
    return hosts


async def _robots_tries(session: AsyncSession, org_id: UUID, target_id: UUID) -> int:
    return await session.scalar(
        select(func.count())
        .select_from(Attempt)
        .where(
            Attempt.org_id == org_id,
            Attempt.target_id == target_id,
            Attempt.error == ERROR_ROBOTS_UNAVAILABLE,
        )
    )


async def _store_page(
    session: AsyncSession,
    attempt: Attempt,
    job: Job,
    record: PageRecord,
    *,
    required_tag: str = "",
) -> tuple[UUID, dict | None]:
    existing = await session.scalar(
        owned(Page, attempt.org_id).where(
            (Page.attempt_id == attempt.id)
            | ((Page.device_id == attempt.device_id) & (Page.client_uid == record.uid))
        )
    )
    if existing:
        return existing.id, None

    req_tag = required_tag or ""
    prev: Page | None = None
    prev_id: UUID | None = None
    prev_hash: str | None = None
    changed: bool | None = None
    if record.error is None and record.content_hash is not None:
        prev = await session.scalar(
            select(Page)
            .join(Job, (Job.org_id == Page.org_id) & (Job.id == Page.job_id))
            .where(
                Page.org_id == attempt.org_id,
                Job.org_id == attempt.org_id,
                Job.source_id == job.source_id,
                Page.url == record.url,
                Page.required_tag == req_tag,
                Page.error.is_(None),
                Page.content_hash.is_not(None),
            )
            .order_by(Page.fetched_at.desc(), Page.id.desc())
            .limit(1)
        )
        if prev is not None:
            prev_id = prev.id
            prev_hash = prev.content_hash
            changed = record.content_hash != prev.content_hash
        else:
            changed = True

    page = Page(
        org_id=attempt.org_id,
        job_id=attempt.job_id,
        attempt_id=attempt.id,
        device_id=attempt.device_id,
        client_uid=record.uid,
        url=record.url,
        final_url=record.final_url,
        http_status=record.http_status,
        error=record.error,
        fetched_at=record.fetched_at,
        content_hash=record.content_hash,
        size_bytes=record.size_bytes,
        previous_page_id=prev_id,
        previous_hash=prev_hash,
        changed=changed,
        required_tag=req_tag,
    )
    session.add(page)
    await session.flush()
    if record.error is None:
        # The bytes stay on the Vahan. This row says which one to ask.
        session.add(
            PageCopy(
                org_id=attempt.org_id,
                page_id=page.id,
                location="device",
                status="stored",
                device_id=attempt.device_id,
                size_bytes=record.size_bytes,
                stored_at=record.fetched_at,
            )
        )
    changed_info = (
        {
            "page_id": str(page.id),
            "job_id": str(job.id),
            "source_id": str(job.source_id),
            "url": page.url,
            "final_url": page.final_url,
            "required_tag": req_tag or None,
            "content_hash": page.content_hash,
            "previous_hash": prev_hash,
            "previous_page_id": str(prev_id) if prev_id else None,
        }
        if prev is not None and changed is True
        else None
    )
    return page.id, changed_info


def _record_script_events(session, device, job, target, body) -> None:
    """What a script did that the pilot should be able to see afterwards."""
    refused = body.sandbox.refused_connections if body.sandbox else 0
    if body.error == ERROR_EXTRA_NAVIGATION or refused:
        trail.record(
            session,
            device.org_id,
            "ungranted_request",
            actor_type="device",
            actor_id=device.id,
            object_type="job",
            object_id=job.id,
            url=target.url,
            extra_navigation=body.error == ERROR_EXTRA_NAVIGATION,
            refused_connections=refused,
            refused_hosts=body.sandbox.refused_hosts if body.sandbox else [],
        )
    elif body.error in (ERROR_BUNDLE_REJECTED, ERROR_SANDBOX_UNSAFE):
        trail.record(
            session,
            device.org_id,
            body.error,
            actor_type="device",
            actor_id=device.id,
            object_type="job",
            object_id=job.id,
            url=target.url,
        )
    if body.sandbox and body.sandbox.killed_by_limit:
        trail.record(
            session,
            device.org_id,
            "sandbox_limit_exceeded",
            actor_type="device",
            actor_id=device.id,
            object_type="job",
            object_id=job.id,
            url=target.url,
            limit=body.sandbox.killed_by_limit,
            exit_code=body.sandbox.exit_code,
        )


async def apply(
    session: AsyncSession,
    memory: RateMemory,
    device: Device,
    attempt_id: UUID,
    body: AttemptResultRequest,
    now: datetime,
) -> Outcome:
    attempt = await get_owned(session, Attempt, device.org_id, attempt_id)
    if attempt.device_id != device.id:
        raise not_found()

    async def _wants_content(page_id: UUID | None, job_row: Job | None) -> bool:
        if page_id is None or job_row is None:
            return False
        src = await session.get(Source, job_row.source_id)
        if src is None:
            return False
        has_s3 = src.storage_target_id is not None and src.storage_mode == "reactive"
        return has_s3 or bool(src.store_on_server)

    if attempt.status == "lost":
        # Too late to change the attempt, but the work is kept.
        lost_job = await get_owned(session, Job, device.org_id, attempt.job_id)
        changed_page = None
        if body.page:
            lost_target = await get_owned(session, JobTarget, device.org_id, attempt.target_id)
            page_id, changed_page = await _store_page(
                session, attempt, lost_job, body.page, required_tag=lost_target.required_tag
            )
        else:
            page_id = await _page_of(session, device.org_id, attempt.id)
        return Outcome(
            AttemptResultResponse(
                page_id=page_id, want_content=await _wants_content(page_id, lost_job)
            ),
            attempt.job_id,
            lost=True,
            changed_page=changed_page,
        )
    if attempt.status != "running":
        # A repeat gets the same answer and changes nothing.
        return Outcome(
            AttemptResultResponse(page_id=await _page_of(session, device.org_id, attempt.id)),
            attempt.job_id,
        )

    job = await get_owned(session, Job, device.org_id, attempt.job_id)
    target = await get_owned(session, JobTarget, device.org_id, attempt.target_id)
    hosts = _hosts(target.url, body.final_url, body.page)
    host = hosts[0]
    egress = attempt.egress_ip
    voided = body.status == ResultStatus.blocked and body.error in PREFLIGHT_ERRORS
    # "blocked" for any other reason made a request, so treat as a failed attempt.
    status = (
        "aborted"
        if voided
        else ("failed" if body.status == ResultStatus.blocked else body.status.value)
    )
    http_error = (
        f"http_{body.http_status}" if body.http_status and body.http_status >= 400 else None
    )

    attempt.status, attempt.finished_at = status, now
    attempt.http_status = body.http_status
    attempt.error = body.error or http_error
    attempt.kind = body.kind.value if body.kind else None
    attempt.bytes_in, attempt.bytes_out = body.bytes_in, body.bytes_out
    attempt.navigations_seen = body.navigations_seen
    attempt.logs = list(body.logs[:MAX_LOG_LINES])
    if body.sandbox is not None:
        attempt.sandbox_exit_code = body.sandbox.exit_code
        attempt.sandbox_killed_by_limit = body.sandbox.killed_by_limit

    changed = False
    if voided:
        # Preflight block: no target request was made.
        target.status = "blocked"
        if body.error == ERROR_SANDBOX_UNSAFE:
            # The device's lock failed its own test. Another device may take the endpoint.
            target.status = "ignored" if job.status == "aborted" else "pending"
            mine = await get_owned(session, Device, device.org_id, device.id)
            mine.sandbox_status = "unsafe"
        elif body.error == ERROR_ROBOTS_UNAVAILABLE:
            # Not a refusal by the site's rules: the host waits and the endpoint stays.
            wait = max(body.retry_after_s or 0, ROBOTS_WAIT_S)
            wait = min(wait, rate_limits.BLOCK_AFTER_S)
            await rate_limits.hold(session, memory, host, egress, wait, now)
            changed = True
            await session.flush()
            if await _robots_tries(session, device.org_id, target.id) < MAX_ROBOTS_TRIES:
                target.status = "ignored" if job.status == "aborted" else "pending"
        trail.record(
            session,
            device.org_id,
            body.error,
            actor_type="device",
            actor_id=device.id,
            object_type="job",
            object_id=job.id,
            url=target.url,
        )
    elif status == "succeeded":
        target.status = "failed" if http_error else "succeeded"
    elif status == "failed":
        target.status = "failed"
    else:  # aborted
        target.status = "ignored" if job.status == "aborted" else "pending"
    if status == "failed":
        job.last_error = attempt.error
    _record_script_events(session, device, job, target, body)

    prev_status = job.status
    page_id = None
    changed_page = None
    if body.page and not voided:
        page_id, changed_page = await _store_page(
            session, attempt, job, body.page, required_tag=target.required_tag
        )
    await session.flush()
    await rate_limits.refresh_in_flight(session, egress, now)

    blocked_host = None
    if not voided:
        await rate_limits.note_completed(session, hosts, egress, now)
        too_long = (body.retry_after_s or 0) > rate_limits.BLOCK_AFTER_S
        # After a redirect both wait: the one that refused, and the one that leads there.
        if body.signal == Signal.blocked or too_long:
            blocked_host = {
                "source_id": str(job.source_id),
                "job_id": str(job.id),
                "host": hosts[0],
                "egress_ip": egress,
            }
            for name in hosts:
                await rate_limits.block(session, name, egress)
                trail.record(
                    session,
                    device.org_id,
                    "host_blocked",
                    actor_type="device",
                    actor_id=device.id,
                    object_type="source",
                    object_id=job.source_id,
                    host=name,
                    egress_ip=egress,
                )
            source = await get_owned(session, Source, device.org_id, job.source_id)
            if source.block_policy == BlockPolicy.pause.value:
                dev = await get_owned(session, Device, device.org_id, device.id)
                if dev.assigned_job_id == job.id:
                    dev.assigned_job_id = None
                if job.status in (JobStatus.queued.value, JobStatus.running.value):
                    await jobs.pause(session, job)
                    trail.record(
                        session,
                        device.org_id,
                        "job_paused_by_policy",
                        actor_type="device",
                        actor_id=device.id,
                        object_type="job",
                        object_id=job.id,
                        host=hosts[0],
                        egress_ip=egress,
                    )
            changed = True
        elif body.signal == Signal.rate_limited or body.http_status in REFUSALS:
            for name in hosts:
                await rate_limits.back_off(session, memory, name, egress, body.retry_after_s, now)
            changed = True
        elif status == "succeeded" and not http_error:
            for name in hosts:
                await rate_limits.reset_refusals(session, memory, name, egress)
    follow_up_id: UUID | None = None
    follow_up_nudge = False
    if not voided and body.extracted_endpoints:
        await jobs.record_discovered_links(
            session, job, attempt.id, target.url, body.extracted_endpoints
        )
        added = await jobs.add_extracted_targets(session, job, attempt.id, body.extracted_endpoints)
        if added is not None:
            follow_up_id, follow_up_nudge = added[0].id, added[1]
    await rate_limits.refresh_in_flight(session, egress, now)
    await jobs.evaluate(session, job)
    completed_job = None
    if prev_status != job.status and job.status in (
        JobStatus.completed.value,
        JobStatus.partially_completed.value,
    ):
        completed_job = {
            "job_id": str(job.id),
            "source_id": str(job.source_id),
            "schedule_id": str(job.schedule_id) if job.schedule_id else None,
            "status": job.status,
            "total_pages": job.total_pages,
            "total_failed_urls": job.total_failed_urls,
            "has_sink": bool(job.completion_sink_pending),
        }
    if follow_up_id is None and job.status != "aborted":
        child = await session.scalar(owned(Job, job.org_id).where(Job.parent_job_id == job.id))
        if child is not None and child.status in ("queued", "running"):
            follow_up_id, follow_up_nudge = child.id, True
    return Outcome(
        AttemptResultResponse(
            page_id=page_id,
            want_content=await _wants_content(page_id, job),
        ),
        job.id,
        source_id=job.source_id if changed else None,
        follow_up_job_id=follow_up_id,
        follow_up_nudge=follow_up_nudge,
        changed_page=changed_page,
        blocked_host=blocked_host,
        completed_job=completed_job,
    )
