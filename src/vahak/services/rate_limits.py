"""Politeness, enforced at the grant.

rate_limit_state is shared by every org and device behind one egress IP. The
limits come from the source making the request.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from vahak.models import Attempt, JobTarget, RateLimitState, SourceRateLimit
from vahak.services.psl import registrable_domain
from vahak.services.urls import host_of
from vahak_protocol.common import Scope

DEFAULT_MIN_INTERVAL_MS = 2000
DEFAULT_MAX_CONCURRENCY = 1
SLOT_LIFE = timedelta(seconds=60)  # valid_for_ms is the wait plus this
FULL_RETRY_MS = 250
MAX_RETRY_MS = 30_000
MAX_WAIT_MS = MAX_RETRY_MS
FIRST_BACKOFF_S = 30
MAX_BACKOFF_S = 900
# A longer Retry-After is treated as a block rather than waited out.
BLOCK_AFTER_S = 3600
# backoff_until holds this while a host is blocked for an IP. The schema has no
# separate column, and only the pilot lifts a block.
BLOCKED_UNTIL = datetime(9999, 1, 1, tzinfo=timezone.utc)
CRAWL_DELAY_LIFE = timedelta(hours=24)


@dataclass(frozen=True)
class Limit:
    min_interval_ms: int
    max_concurrency: int


@dataclass(frozen=True)
class Effective:
    """What one request must pass: its host entry, and its domain entry if ruled."""

    host_name: str
    domain_name: str
    host: Limit
    domain: Limit | None


@dataclass(frozen=True)
class Decision:
    start_at: datetime | None
    retry_after_ms: int = 0
    reason: str | None = None  # "full", "backoff" or "blocked"


def strictest(limits: Iterable[Limit]) -> Limit:
    limits = list(limits)
    return Limit(max(x.min_interval_ms for x in limits), min(x.max_concurrency for x in limits))


def effective(rules: Iterable[SourceRateLimit], host: str, crawl_delay_ms: int = 0) -> Effective:
    domain = registrable_domain(host)
    by_key = {(r.scope, r.name): Limit(r.min_interval_ms, r.max_concurrency) for r in rules}
    host_rule = by_key.get((Scope.host.value, host))
    domain_rule = by_key.get((Scope.registrable_domain.value, domain))
    found = [r for r in (host_rule, domain_rule) if r]
    limit = strictest(found) if found else Limit(DEFAULT_MIN_INTERVAL_MS, DEFAULT_MAX_CONCURRENCY)
    if crawl_delay_ms > limit.min_interval_ms:
        limit = Limit(crawl_delay_ms, limit.max_concurrency)
    return Effective(host, domain, limit, domain_rule)


class RateMemory:
    """Hot in-memory cache backed by rate_limit_state for restart resilience."""

    def __init__(self) -> None:
        self.refusals: dict[tuple[str, str], int] = {}
        self._crawl_delay: dict[tuple[str, str], tuple[int, datetime]] = {}
        self.backoffs: set[tuple[str, str]] = set()

    def set_crawl_delay(self, host: str, egress: str, seconds: float, now: datetime) -> None:
        self._crawl_delay[(host, egress)] = (int(seconds * 1000), now + CRAWL_DELAY_LIFE)

    def crawl_delay_ms(self, host: str, egress: str, now: datetime) -> int:
        delay, until = self._crawl_delay.get((host, egress), (0, now))
        return delay if until > now else 0


async def set_crawl_delay(
    session: AsyncSession,
    memory: RateMemory,
    host: str,
    egress: str,
    seconds: float,
    now: datetime,
) -> None:
    delay_ms = int(seconds * 1000)
    until = now + CRAWL_DELAY_LIFE
    memory.set_crawl_delay(host, egress, seconds, now)
    row = await _entry_for_write(session, Scope.host.value, host, egress)
    row.crawl_delay_ms = delay_ms
    row.crawl_delay_until = until


async def crawl_delay_ms(
    session: AsyncSession, memory: RateMemory, host: str, egress: str, now: datetime
) -> int:
    cached = memory.crawl_delay_ms(host, egress, now)
    if cached:
        return cached
    row = await entry(session, Scope.host.value, host, egress)
    if row and row.crawl_delay_until and row.crawl_delay_until > now and row.crawl_delay_ms > 0:
        memory._crawl_delay[(host, egress)] = (row.crawl_delay_ms, row.crawl_delay_until)
        return row.crawl_delay_ms
    return 0


async def reset_refusals(session: AsyncSession, memory: RateMemory, host: str, egress: str) -> None:
    memory.refusals.pop((host, egress), None)
    row = await entry(session, Scope.host.value, host, egress)
    if row is not None:
        row.refusal_count = 0


async def live_hosts(session: AsyncSession, egress: str, now: datetime) -> list[str]:
    """Hosts of the attempts holding a slot from this IP, across every org on purpose."""
    urls = await session.scalars(
        select(JobTarget.url)
        .join(Attempt, (Attempt.org_id == JobTarget.org_id) & (Attempt.target_id == JobTarget.id))
        .where(
            Attempt.status == "running",
            Attempt.egress_ip == egress,
            Attempt.started_at > now - SLOT_LIFE,
        )
    )
    return [host_of(url) for url in urls]


def _count(hosts: list[str], scope: str, name: str) -> int:
    if scope == Scope.host.value:
        return sum(h == name for h in hosts)
    return sum(registrable_domain(h) == name for h in hosts)


async def entry(session: AsyncSession, scope: str, name: str, egress: str) -> RateLimitState | None:
    return await session.get(RateLimitState, (scope, name, egress))


async def _entry_for_write(
    session: AsyncSession, scope: str, name: str, egress: str
) -> RateLimitState:
    stmt_select = (
        select(RateLimitState)
        .where(
            RateLimitState.scope == scope,
            RateLimitState.name == name,
            RateLimitState.egress_ip == egress,
        )
        .with_for_update()
    )
    row = await session.scalar(stmt_select)
    if row is None:
        dialect = session.get_bind().dialect.name
        insert_fn = pg_insert if dialect == "postgresql" else sqlite_insert
        await session.execute(
            insert_fn(RateLimitState)
            .values(
                scope=scope,
                name=name,
                egress_ip=egress,
                in_flight=0,
                refusal_count=0,
                crawl_delay_ms=0,
            )
            .on_conflict_do_nothing(index_elements=["scope", "name", "egress_ip"])
        )
        row = await session.scalar(stmt_select)
        assert row is not None
    return row


async def decide(
    session: AsyncSession, rules: Effective, egress: str, now: datetime, in_flight_hosts: list[str]
) -> Decision:
    start = now
    checks = [
        (Scope.host.value, rules.host_name, rules.host),
        (Scope.registrable_domain.value, rules.domain_name, rules.domain),
    ]
    host_entry = await entry(session, Scope.host.value, rules.host_name, egress)
    if host_entry and host_entry.backoff_until and host_entry.backoff_until > now:
        if host_entry.backoff_until >= BLOCKED_UNTIL:
            return Decision(None, MAX_RETRY_MS, "blocked")
        remaining = int((host_entry.backoff_until - now).total_seconds() * 1000) + 1
        return Decision(None, min(remaining, MAX_RETRY_MS), "backoff")
    for scope, name, limit in checks:
        if limit is None:
            continue
        if _count(in_flight_hosts, scope, name) >= limit.max_concurrency:
            return Decision(None, FULL_RETRY_MS, "full")
        state = await entry(session, scope, name, egress)
        if state and state.last_request_at:
            start = max(
                start, state.last_request_at + timedelta(milliseconds=limit.min_interval_ms)
            )
    wait_ms = int((start - now).total_seconds() * 1000)
    if wait_ms > MAX_WAIT_MS:
        return Decision(None, min(wait_ms, MAX_RETRY_MS), "interval")
    return Decision(start)


async def reserve(
    session: AsyncSession, host: str, egress: str, start_at: datetime, now: datetime
) -> None:
    """Record the start the grant allows on both entries. The attempt must be flushed."""
    hosts = await live_hosts(session, egress, now)
    for scope, name in (
        (Scope.host.value, host),
        (Scope.registrable_domain.value, registrable_domain(host)),
    ):
        row = await _entry_for_write(session, scope, name, egress)
        row.last_request_at = max(start_at, row.last_request_at or start_at)
        row.in_flight = _count(hosts, scope, name)


async def note_completed(
    session: AsyncSession, hosts: list[str], egress: str, now: datetime
) -> None:
    """Advance last_request_at to completion time so preflight delays shrink nothing."""
    seen: set[tuple[str, str]] = set()
    for host in hosts:
        for pair in (
            (Scope.host.value, host),
            (Scope.registrable_domain.value, registrable_domain(host)),
        ):
            if pair in seen:
                continue
            seen.add(pair)
            row = await _entry_for_write(session, pair[0], pair[1], egress)
            row.last_request_at = max(now, row.last_request_at or now)


async def refresh_in_flight(session: AsyncSession, egress: str, now: datetime) -> None:
    """in_flight is recounted from the running attempts, so it cannot drift."""
    hosts = await live_hosts(session, egress, now)
    rows = await session.scalars(select(RateLimitState).where(RateLimitState.egress_ip == egress))
    for row in rows:
        row.in_flight = _count(hosts, row.scope, row.name)


async def back_off(
    session: AsyncSession,
    memory: RateMemory,
    host: str,
    egress: str,
    retry_after_s: int | None,
    now: datetime,
) -> str:
    """After a 429 or 503. On the host entry only. Returns the new condition."""
    if retry_after_s is not None and retry_after_s > BLOCK_AFTER_S:
        await block(session, host, egress)
        return "blocked"
    row = await _entry_for_write(session, Scope.host.value, host, egress)
    key = (host, egress)
    prev = memory.refusals[key] if key in memory.refusals else row.refusal_count
    count = prev + 1
    row.refusal_count = count
    memory.refusals[key] = count
    seconds = (
        retry_after_s
        if retry_after_s is not None
        else min(MAX_BACKOFF_S, FIRST_BACKOFF_S * 2 ** min(count - 1, 10))
    )
    await hold(session, memory, host, egress, seconds, now)
    return "backing_off"


async def hold(
    session: AsyncSession,
    memory: RateMemory,
    host: str,
    egress: str,
    seconds: int,
    now: datetime,
) -> None:
    """Keep everyone behind this IP off the host for a while."""
    row = await _entry_for_write(session, Scope.host.value, host, egress)
    until = now + timedelta(seconds=seconds)
    row.backoff_until = max(until, row.backoff_until or until)
    memory.backoffs.add((host, egress))


async def block(session: AsyncSession, host: str, egress: str) -> None:
    row = await _entry_for_write(session, Scope.host.value, host, egress)
    row.backoff_until = BLOCKED_UNTIL


def condition(row: RateLimitState | None, now: datetime) -> tuple[str, datetime | None]:
    if row is None or row.backoff_until is None or row.backoff_until <= now:
        return "healthy", None
    if row.backoff_until >= BLOCKED_UNTIL:
        return "blocked", None
    return "backing_off", row.backoff_until
