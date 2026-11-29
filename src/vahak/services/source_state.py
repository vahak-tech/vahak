"""The source_state event: what each Vahan on a source should know right now."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from vahak.api.netutil import egress_key
from vahak.ids import utcnow
from vahak.models import Device, Job, JobTarget, SourceRateLimit
from vahak.services import rate_limits
from vahak.services.access import owned
from vahak.services.hub import Hub, Message
from vahak.services.urls import host_of
from vahak_protocol.common import RateRule, Scope
from vahak_protocol.events import HostState, SourceState


def wire_rules(rows) -> list[RateRule]:
    return [
        RateRule(
            scope=r.scope,
            name=r.name,
            min_interval_ms=r.min_interval_ms,
            max_concurrency=r.max_concurrency,
        )
        for r in sorted(rows, key=lambda r: (r.scope, r.name))
    ]


async def source_rules(
    session: AsyncSession, org_id: UUID, source_id: UUID
) -> list[SourceRateLimit]:
    return list(
        await session.scalars(
            owned(SourceRateLimit, org_id).where(SourceRateLimit.source_id == source_id)
        )
    )


async def build(session: AsyncSession, org_id: UUID, source_id: UUID, egress: str) -> SourceState:
    now = utcnow()
    rules = await source_rules(session, org_id, source_id)
    urls = await session.scalars(
        owned(JobTarget, org_id)
        .with_only_columns(JobTarget.url)
        .join(Job, (Job.org_id == JobTarget.org_id) & (Job.id == JobTarget.job_id))
        .where(Job.source_id == source_id, JobTarget.status.in_(("pending", "running")))
    )
    names = {host_of(u) for u in urls} | {r.name for r in rules if r.scope == Scope.host.value}
    hosts = []
    for name in sorted(names):
        row = await rate_limits.entry(session, Scope.host.value, name, egress)
        state, until = rate_limits.condition(row, now)
        hosts.append(HostState(scope=Scope.host, name=name, state=state, backoff_until=until))
    return SourceState(
        source_id=source_id, rate_rules=wire_rules(rules), hosts=hosts, updated_at=now
    )


async def devices_on_source(session: AsyncSession, org_id: UUID, source_id: UUID) -> list[Device]:
    query = (
        owned(Device, org_id)
        .join(Job, (Job.org_id == Device.org_id) & (Job.id == Device.assigned_job_id))
        .where(Job.source_id == source_id, Device.status == "paired")
    )
    return list(await session.scalars(query))


async def publish(session: AsyncSession, hub: Hub, org_id: UUID, source_id: UUID) -> None:
    """To every Vahan working on a job of the source. Not stored."""
    for device in await devices_on_source(session, org_id, source_id):
        if hub.is_connected(device.id) and device.egress_ip:
            state = await build(session, org_id, source_id, egress_key(device.egress_ip))
            hub.send_device(device.id, Message("source_state", state.model_dump_json()))
    hub.publish(org_id, "source", source_id)
