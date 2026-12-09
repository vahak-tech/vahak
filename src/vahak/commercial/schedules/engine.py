"""Event-driven precision scheduler loop and post-pass notification dispatcher."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select

from vahak.commercial import alerts
from vahak.commercial.schedules import service
from vahak.commercial.schedules.service import DuePassResult
from vahak.commercial.store import current_entitlements
from vahak.ids import utcnow
from vahak.models import JobSchedule
from vahak.services import commands
from vahak.state import AppState

log = logging.getLogger("vahak.schedules.engine")
MAX_IDLE_SLEEP_S = 60.0


async def dispatch_pass_effects(state: AppState, pass_res: DuePassResult) -> None:
    """Publish SSE updates, push abort commands, emit alerts, and wake Vahans."""
    if pass_res.commands:
        commands.push(state.hub, pass_res.commands)

    for org_id, schedule_id in pass_res.schedule_ids_touched:
        state.hub.publish(org_id, "schedule", schedule_id)

    nudge_orgs: set[UUID] = set()
    for job in pass_res.jobs:
        state.hub.publish(job.org_id, "job", job.id)
        nudge_orgs.add(job.org_id)

    for org_id, event_type, data, source_id in pass_res.alerts_to_emit:
        await alerts.emit_event(state, org_id, event_type, data, source_id=source_id)

    if nudge_orgs:
        from vahak.services.nudge import job_available

        for org_id in nudge_orgs:
            await job_available(state, org_id)


async def run_due_pass(state: AppState, now: datetime | None = None) -> DuePassResult:
    """Run one transactional scheduler pass and dispatch its side effects."""
    now_utc = now or utcnow()
    async with state.db.write() as session:
        pass_res = await service.run_due_schedules(session, now_utc, state=state)
    await dispatch_pass_effects(state, pass_res)
    return pass_res


async def next_wakeup_delay(state: AppState, *, max_sleep_s: float = MAX_IDLE_SLEEP_S) -> float:
    """Compute seconds until the earliest enabled schedule (or pending queued run) is due."""
    now = utcnow()
    async with state.db.read() as session:
        ent = await current_entitlements(session, state.config, now=now)
        if not ent.features.scheduled_jobs:
            return max_sleep_s
        has_queued = await session.scalar(
            select(JobSchedule.id)
            .where(JobSchedule.enabled.is_(True), JobSchedule.queued_runs > 0)
            .limit(1)
        )
        if has_queued is not None:
            return 0.0
        earliest = await session.scalar(
            select(func.min(JobSchedule.next_run_at)).where(JobSchedule.enabled.is_(True))
        )
    if earliest is None:
        return max_sleep_s
    delay = (earliest - now).total_seconds()
    return max(0.0, min(delay, max_sleep_s))


async def run_forever(state: AppState) -> None:
    """Precision timer loop waking immediately on schedule mutations or earliest next_run_at."""
    while True:
        try:
            delay = await next_wakeup_delay(state)
            if delay > 0:
                state.schedule_wake.clear()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(state.schedule_wake.wait(), timeout=delay)
                continue
            await run_due_pass(state)
            # Tiny yield to avoid spinning if a pass leaves an active queued job waiting to finish.
            await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("scheduler pass failed")
            await asyncio.sleep(1.0)
