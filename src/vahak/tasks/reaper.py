"""The periodic task: lost attempts, expired slots and pruning."""

import asyncio
import logging
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vahak.commercial import alerts
from vahak.ids import utcnow
from vahak.models import (
    AdminSession,
    Attempt,
    Device,
    DeviceCommand,
    Heartbeat,
    Job,
    JobTarget,
    Page,
    PairingCode,
    RateLimitState,
    RelayRequest,
    Source,
    SourceRateLimit,
)
from vahak.services import (
    commands,
    jobs,
    rate_limits,
    schedules,
    settings,
    sinks,
    source_state,
    storage,
    trail,
)
from vahak.services.access import get_owned
from vahak.services.urls import host_of

log = logging.getLogger("vahak.reaper")
HEARTBEAT_LIFE = timedelta(hours=48)
UNAPPROVED_LIFE = timedelta(hours=24)  # proposed
EXPIRED_COMMAND_LIFE = timedelta(days=1)


async def _losses_in_a_row(session: AsyncSession, org_id, target_id) -> int:
    statuses = await session.scalars(
        select(Attempt.status)
        .where(Attempt.org_id == org_id, Attempt.target_id == target_id)
        .order_by(Attempt.number.desc())
    )
    count = 0
    for status in statuses:
        if status != "lost":
            break
        count += 1
    return count


async def close_lost(session: AsyncSession, lost_after: timedelta, now: datetime) -> list[Attempt]:
    """A device silent for 5 minutes while holding an attempt has lost it.

    Runs across every org: this is the server's own housekeeping.
    """
    cutoff = now - lost_after
    rows = list(
        await session.scalars(
            select(Attempt)
            .join(Device, (Device.org_id == Attempt.org_id) & (Device.id == Attempt.device_id))
            .where(
                Attempt.status == "running",
                Attempt.started_at <= now,
                func.coalesce(Device.last_seen_at, Attempt.started_at) < cutoff,
            )
        )
    )
    limit = await settings.get(session, settings.MAX_LOSS_RETRIES)
    for attempt in rows:
        attempt.status, attempt.finished_at, attempt.error = "lost", now, "device_silent"
        await session.flush()
        job = await get_owned(session, Job, attempt.org_id, attempt.job_id)
        target = await get_owned(session, JobTarget, attempt.org_id, attempt.target_id)
        losses = await _losses_in_a_row(session, attempt.org_id, target.id)
        if job.status == "aborted":
            target.status = "ignored"
        elif limit is not None and losses > limit:
            target.status = "failed"
            job.last_error = "lost_retry_limit"
        else:
            # The next grant creates the retry with retry_of set.
            target.status = "pending"
        trail.record(
            session,
            attempt.org_id,
            "attempt_lost",
            object_type="attempt",
            object_id=attempt.id,
            device_id=str(attempt.device_id),
            target_status=target.status,
        )
        await rate_limits.refresh_in_flight(session, attempt.egress_ip, now)
        await jobs.evaluate(session, job)
    return rows


async def prune(session: AsyncSession, now: datetime) -> list[RelayRequest]:
    await session.execute(delete(Heartbeat).where(Heartbeat.at < now - HEARTBEAT_LIFE))
    expired = await session.scalars(
        select(DeviceCommand).where(
            DeviceCommand.status.in_(("pending", "delivered")), DeviceCommand.expires_at <= now
        )
    )
    for command in expired:
        command.status = "expired"
    await session.execute(
        delete(DeviceCommand).where(
            (
                (DeviceCommand.status == "expired")
                & (DeviceCommand.expires_at < now - EXPIRED_COMMAND_LIFE)
            )
            | (
                (DeviceCommand.status == "acked")
                & (DeviceCommand.acked_at < now - EXPIRED_COMMAND_LIFE)
            )
        )
    )
    expired_relays = list(
        await session.scalars(
            select(RelayRequest).where(
                RelayRequest.status == "pending", RelayRequest.expires_at <= now
            )
        )
    )
    for req in expired_relays:
        req.status = "expired"
    await session.execute(
        delete(RelayRequest).where(
            RelayRequest.status != "pending",
            RelayRequest.created_at < now - EXPIRED_COMMAND_LIFE,
        )
    )
    await session.execute(delete(AdminSession).where(AdminSession.expires_at < now))

    # Pending devices from owner requests: never approved, or approved and then left with
    # a code that expired or was revoked.
    has_code = select(PairingCode.device_id)
    unapproved = await session.scalars(
        select(Device).where(
            Device.status == "pending",
            Device.created_at < now - UNAPPROVED_LIFE,
            Device.id.not_in(has_code),
        )
    )
    stale = list(unapproved)
    lapsed = await session.scalars(
        select(Device).where(
            Device.status == "pending",
            Device.id.in_(
                select(PairingCode.device_id).where(
                    PairingCode.origin == "owner_request",
                    PairingCode.used_at.is_(None),
                    PairingCode.revoked_at.is_not(None) | (PairingCode.expires_at <= now),
                )
            ),
            Device.id.not_in(
                select(PairingCode.device_id).where(
                    PairingCode.revoked_at.is_(None),
                    PairingCode.used_at.is_(None),
                    (PairingCode.expires_at.is_(None)) | (PairingCode.expires_at > now),
                )
            ),
        )
    )
    stale += list(lapsed)
    for device in stale:
        await session.execute(
            delete(PairingCode).where(
                PairingCode.org_id == device.org_id, PairingCode.device_id == device.id
            )
        )
        await session.delete(device)
    return expired_relays


async def _run_periodic_offloads(
    session: AsyncSession, state, now: datetime
) -> list[DeviceCommand]:
    sources = list(
        await session.scalars(
            select(Source).where(
                Source.archived_at.is_(None),
                Source.storage_mode == "periodic",
            )
        )
    )
    queued: list[DeviceCommand] = []
    for src in sources:
        has_dest = src.storage_target_id is not None or bool(src.store_on_server)
        if not has_dest:
            continue
        interval = timedelta(seconds=max(src.storage_interval or 300, 1))
        recent = await session.scalar(
            select(RelayRequest.id)
            .join(Page, (Page.org_id == RelayRequest.org_id) & (Page.id == RelayRequest.page_id))
            .join(Job, (Job.org_id == Page.org_id) & (Job.id == Page.job_id))
            .where(
                Job.org_id == src.org_id,
                Job.source_id == src.id,
                RelayRequest.kind == "push",
                RelayRequest.created_at > now - interval,
            )
            .limit(1)
        )
        if recent is not None:
            continue
        pages = list(
            await session.scalars(
                select(Page)
                .join(Job, (Job.org_id == Page.org_id) & (Job.id == Page.job_id))
                .where(Page.org_id == src.org_id, Job.source_id == src.id)
            )
        )
        if pages:
            queued.extend(
                await storage.queue_push_for_pages(
                    session,
                    org_id=src.org_id,
                    pages=pages,
                    only_missing_destination=src,
                )
            )
    return queued


async def _affected_sources(session: AsyncSession, ended_hosts: set[str]) -> list[Source]:
    by_rule = select(SourceRateLimit.source_id).where(
        SourceRateLimit.scope == "host", SourceRateLimit.name.in_(ended_hosts)
    )
    active_targets = await session.execute(
        select(Job.source_id, JobTarget.url)
        .join(JobTarget, (Job.org_id == JobTarget.org_id) & (Job.id == JobTarget.job_id))
        .where(JobTarget.status.in_(("pending", "running")))
    )
    by_target = {source_id for source_id, url in active_targets if host_of(url) in ended_hosts}
    by_rule_ids = set(await session.scalars(by_rule))
    all_sources = list(await session.scalars(select(Source)))
    return [
        s
        for s in all_sources
        if s.id in by_rule_ids or s.id in by_target or host_of(s.base_url) in ended_hosts
    ]


async def _detect_offline_devices(
    session: AsyncSession, offline_after: timedelta, now: datetime
) -> list[dict]:
    cutoff = now - offline_after
    rows = list(
        await session.scalars(
            select(Device).where(
                Device.status == "paired",
                Device.last_seen_at.is_not(None),
                Device.last_seen_at < cutoff,
                Device.offline_alerted_at.is_(None),
            )
        )
    )
    out: list[dict] = []
    for dev in rows:
        dev.offline_alerted_at = now
        out.append(
            {
                "org_id": dev.org_id,
                "device_id": str(dev.id),
                "device_name": dev.name,
                "last_seen_at": dev.last_seen_at.isoformat() if dev.last_seen_at else None,
            }
        )
    return out


async def run_once(state, now: datetime | None = None) -> list[Attempt]:
    now = now or utcnow()
    ended_hosts: set[str] = set()
    expired_relays: list[RelayRequest] = []
    push_cmds: list[DeviceCommand] = []
    scheduled_jobs: list[Job] = []
    offline_devices: list[dict] = []
    async with state.db.write() as session:
        lost = await close_lost(session, timedelta(seconds=state.config.lost_after_s), now)
        held = await session.scalars(
            select(RateLimitState.egress_ip).where(RateLimitState.in_flight > 0).distinct()
        )
        for egress in list(held):
            await rate_limits.refresh_in_flight(session, egress, now)
        expired_backoffs = await session.scalars(
            select(RateLimitState).where(
                RateLimitState.scope == "host",
                RateLimitState.backoff_until.is_not(None),
                RateLimitState.backoff_until <= now,
            )
        )
        for row in list(expired_backoffs):
            row.backoff_until = None
            state.memory.backoffs.discard((row.name, row.egress_ip))
            ended_hosts.add(row.name)
        expired_relays = await prune(session, now)
        push_cmds = await _run_periodic_offloads(session, state, now)
        scheduled_jobs = await schedules.run_due_schedules(session, now)
        offline_devices = await _detect_offline_devices(
            session, timedelta(seconds=state.config.offline_after_s), now
        )

    for req in expired_relays:
        state.hub.fail_relay(req.id, TimeoutError("Relay request expired."))
    if push_cmds:
        commands.push(state.hub, push_cmds)

    # Tell Vahans and dashboards when a timed backoff has ended.
    if ended_hosts:
        affected_orgs = set()
        async with state.db.read() as session:
            for source in await _affected_sources(session, ended_hosts):
                affected_orgs.add(source.org_id)
                await source_state.publish(session, state.hub, source.org_id, source.id)
        for org_id in affected_orgs:
            state.hub.publish(org_id, "host", org_id)

    for attempt in lost:
        state.hub.publish(attempt.org_id, "attempt", attempt.id)
        state.hub.publish(attempt.org_id, "job", attempt.job_id)
    for job in scheduled_jobs:
        state.hub.publish(job.org_id, "job", job.id)
        if job.schedule_id:
            state.hub.publish(job.org_id, "schedule", job.schedule_id)
    for info in offline_devices:
        await alerts.emit_event(
            state,
            info["org_id"],
            "device_offline",
            {k: v for k, v in info.items() if k != "org_id"},
        )
        state.hub.publish(info["org_id"], "device", info["device_id"])
    await sinks.process_pending_sinks(state, now)
    nudge_orgs = {a.org_id for a in lost} | {j.org_id for j in scheduled_jobs}
    if nudge_orgs:
        from vahak.services.nudge import job_available

        for org_id in nudge_orgs:
            await job_available(state, org_id)
    state.limits.prune()
    return lost


async def run_forever(state) -> None:
    while True:
        await asyncio.sleep(state.config.reaper_interval_s)
        try:
            await run_once(state)
        except Exception:
            log.exception("reaper pass failed")
