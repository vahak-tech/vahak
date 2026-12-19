"""Jobs and their endpoints. A job's status follows its endpoints."""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vahak.api.errors import ApiError, not_found
from vahak.ids import utcnow
from vahak.models import Attempt, Bundle, Job, JobDiscoveredLink, JobTarget, Source
from vahak.services import commands, tags, trail
from vahak.services.access import get_owned, owned
from vahak.services.urls import check_url
from vahak_protocol.common import JobStatus, StartMode
from vahak_protocol.errors import ErrorCode
from vahak_protocol.sandbox import BundleRef

MAX_DISCOVERY_DEPTH = 10

TERMINAL = (
    JobStatus.completed.value,
    JobStatus.partially_completed.value,
    JobStatus.aborted.value,
)


def _conflict(message: str, job: Job) -> ApiError:
    return ApiError(ErrorCode.conflict, message, details={"state": job.status})


def clean_urls(urls: list[str]) -> list[str]:
    cleaned, bad = [], []
    for index, url in enumerate(urls):
        try:
            cleaned.append(check_url(url))
        except (ValueError, UnicodeError) as problem:
            bad.append({"field": f"urls.{index}", "problem": str(problem)})
    if bad:
        raise ApiError(
            ErrorCode.invalid_request,
            "Some endpoints are not valid.",
            details={"fields": bad[:50]},
        )
    return list(dict.fromkeys(cleaned))


def _normalize_name(name: str | None) -> str | None:
    if name is None:
        return None
    stripped = name.strip()
    return stripped[:200] or None


async def ancestor_chain_ids(session: AsyncSession, org_id: UUID, job: Job) -> list[UUID]:
    """Return [job.id, parent.id, ...] up to MAX_DISCOVERY_DEPTH + 1 entries."""
    chain: list[UUID] = [job.id]
    seen: set[UUID] = {job.id}
    cursor = job.parent_job_id
    while cursor is not None and cursor not in seen and len(chain) <= MAX_DISCOVERY_DEPTH + 1:
        seen.add(cursor)
        chain.append(cursor)
        cursor = await session.scalar(
            select(Job.parent_job_id).where(Job.org_id == org_id, Job.id == cursor)
        )
    return chain


async def chain_target_urls(session: AsyncSession, org_id: UUID, chain_ids: list[UUID]) -> set[str]:
    if not chain_ids:
        return set()
    return set(
        await session.scalars(
            select(JobTarget.url).where(JobTarget.org_id == org_id, JobTarget.job_id.in_(chain_ids))
        )
    )


async def job_extras(
    session: AsyncSession, org_id: UUID, job_id: UUID
) -> tuple[int, int, str | None, UUID | None]:
    """Return (discovered_count, requests_count, first_target_url, follow_up_job_id)."""
    discovered = (
        await session.scalar(
            select(func.count())
            .select_from(JobDiscoveredLink)
            .where(JobDiscoveredLink.org_id == org_id, JobDiscoveredLink.job_id == job_id)
        )
        or 0
    )
    requests_count = (
        await session.scalar(
            select(func.count())
            .select_from(Attempt)
            .where(Attempt.org_id == org_id, Attempt.job_id == job_id)
        )
        or 0
    )
    first_target_url = await session.scalar(
        select(JobTarget.url)
        .where(JobTarget.org_id == org_id, JobTarget.job_id == job_id)
        .order_by(JobTarget.created_at, JobTarget.id)
        .limit(1)
    )
    follow_up_job_id = await session.scalar(
        select(Job.id).where(Job.org_id == org_id, Job.parent_job_id == job_id).limit(1)
    )
    return discovered, requests_count, first_target_url, follow_up_job_id


async def list_discovered_links(
    session: AsyncSession, job: Job, *, limit: int = 500, offset: int = 0
) -> tuple[list[dict], int]:
    """List discovered endpoints on a job with already_seen_in_chain flags."""
    base = owned(JobDiscoveredLink, job.org_id).where(JobDiscoveredLink.job_id == job.id)
    total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = list(
        await session.scalars(
            base.order_by(JobDiscoveredLink.created_at, JobDiscoveredLink.id)
            .offset(offset)
            .limit(limit)
        )
    )
    chain_ids = await ancestor_chain_ids(session, job.org_id, job)
    seen_urls = await chain_target_urls(session, job.org_id, chain_ids)
    items = [
        {
            "id": str(row.id),
            "url": row.url,
            "discovered_from_url": row.discovered_from_url,
            "source_attempt_id": str(row.source_attempt_id) if row.source_attempt_id else None,
            "created_at": row.created_at,
            "already_seen_in_chain": row.url in seen_urls,
        }
        for row in rows
    ]
    return items, total


async def counts(session: AsyncSession, org_id: UUID, job_id: UUID) -> dict[str, int]:
    rows = await session.execute(
        select(JobTarget.status, func.count())
        .where(JobTarget.org_id == org_id, JobTarget.job_id == job_id)
        .group_by(JobTarget.status)
    )
    return dict(rows.all())


async def evaluate(session: AsyncSession, job: Job) -> None:
    """Recompute status and totals after any change to the endpoints."""
    await session.flush()
    tally = await counts(session, job.org_id, job.id)
    job.total_pages = tally.get("succeeded", 0)
    job.total_failed_urls = tally.get("failed", 0)
    if job.status in (JobStatus.prepared.value, JobStatus.aborted.value):
        return
    if tally.get("pending", 0) or tally.get("running", 0):
        if job.status != JobStatus.paused.value:
            job.status = (JobStatus.running if job.started_at else JobStatus.queued).value
        return
    done = (
        JobStatus.partially_completed
        if (tally.get("failed") or tally.get("blocked"))
        else JobStatus.completed
    ).value
    if done == JobStatus.completed.value:
        job.last_error = None
    if job.status != done:
        await _finish(session, job, done)


async def _maybe_start_follow_up(session: AsyncSession, parent: Job, follow_up: Job) -> bool:
    if (
        follow_up.requested_by_user_id is None
        or follow_up.status != JobStatus.prepared.value
        or follow_up.instruction is None
        or not await counts(session, follow_up.org_id, follow_up.id)
    ):
        return False
    if follow_up.start_mode == StartMode.as_they_arrive.value:
        await start_job(session, follow_up)
        return True
    if (
        follow_up.start_mode == StartMode.after_endpoints.value
        and parent.status in (JobStatus.completed.value, JobStatus.partially_completed.value)
        and parent.total_pages > 0
    ):
        await start_job(session, follow_up)
        return True
    return False


async def _finish(session: AsyncSession, job: Job, status: str) -> None:
    job.status = status
    first_time = job.finished_at is None
    # finished_at keeps the first ending, which is also how a reopened job is known
    # to have been counted: the source's run totals change once per job.
    job.finished_at = job.finished_at or utcnow()
    source = await get_owned(session, Source, job.org_id, job.source_id)
    if first_time:
        source.total_runs += 1
    source.last_run_at, source.last_run_status = utcnow(), status
    if status != JobStatus.aborted.value:
        if job.on_complete_export_format or job.on_complete_webhook_url:
            job.completion_sink_pending = True
        if job.total_pages > 0:
            follow_up = await session.scalar(
                owned(Job, job.org_id).where(Job.parent_job_id == job.id)
            )
            if follow_up is not None:
                await _maybe_start_follow_up(session, job, follow_up)
    if job.schedule_id is not None:
        from vahak.commercial import schedules

        await schedules.on_job_finished(session, job, status)


def _resolve_child_sinks(
    parent: Job,
    *,
    export_format: str | None = None,
    storage_target_id: UUID | None = None,
    webhook_url: str | None = None,
    webhook_secret_ciphertext: str | None = None,
    base: Job | None = None,
) -> tuple[str | None, UUID | None, str | None, str | None]:
    """Inherit parent completion sinks onto discovery follow-ups unless overridden."""
    base_fmt = base.on_complete_export_format if base is not None else None
    base_target = base.on_complete_storage_target_id if base is not None else None
    fmt = (
        export_format
        if export_format is not None
        else (base_fmt or parent.on_complete_export_format)
    )
    target_id = (
        storage_target_id
        if storage_target_id is not None
        else (base_target or parent.on_complete_storage_target_id)
    )
    if webhook_url is not None:
        wh_url = webhook_url
        wh_secret = webhook_secret_ciphertext
    elif base is not None and base.on_complete_webhook_url is not None:
        wh_url = base.on_complete_webhook_url
        wh_secret = webhook_secret_ciphertext or base.on_complete_webhook_secret_ciphertext
    else:
        wh_url = parent.on_complete_webhook_url
        wh_secret = webhook_secret_ciphertext or parent.on_complete_webhook_secret_ciphertext
    return fmt, target_id, wh_url, wh_secret


def _effective_instruction(
    instruction: dict | None, parameters: dict | None
) -> tuple[dict | None, dict]:
    params = dict(parameters or {})
    if instruction is None:
        return None, params
    merged = {**(instruction.get("params") or {}), **params}
    return {**instruction, "params": merged}, params


async def _resolve_job_instruction(
    session: AsyncSession,
    org_id: UUID,
    source: Source,
    *,
    bundle_id: UUID | None,
    parameters: dict | None,
) -> tuple[dict | None, int | None, UUID | None, dict]:
    """Resolve effective bundle instruction, version, bundle_id, and parameters for a job."""
    if bundle_id is not None:
        bundle = await get_owned(session, Bundle, org_id, bundle_id)
        if source.instruction and str(bundle.id) == str(source.instruction.get("bundle_id")):
            base_instruction = source.instruction
        else:
            base_instruction = BundleRef(
                bundle_id=bundle.id,
                sha256=bundle.sha256,
                version=bundle.version,
                entrypoint=bundle.manifest["entrypoint"],
                params={},
            ).model_dump(mode="json")
        instr_version: int | None = bundle.version
        resolved_bundle_id: UUID | None = bundle.id
    else:
        base_instruction = source.instruction
        instr_version = source.instruction_version
        resolved_bundle_id = UUID(source.instruction["bundle_id"]) if source.instruction else None
    eff_instr, eff_params = _effective_instruction(base_instruction, parameters)
    return eff_instr, instr_version, resolved_bundle_id, eff_params


async def create(
    session: AsyncSession,
    org_id: UUID,
    user_id: UUID | None,
    source_id: UUID,
    urls: list[str],
    *,
    start: bool,
    name: str | None = None,
    auto_follow_up: bool = False,
    parent_job_id: UUID | None = None,
    start_mode: StartMode = StartMode.after_endpoints,
    bundle_id: UUID | None = None,
    parameters: dict | None = None,
    schedule_id: UUID | None = None,
    on_complete_export_format: str | None = None,
    on_complete_storage_target_id: UUID | None = None,
    on_complete_webhook_url: str | None = None,
    on_complete_webhook_secret_ciphertext: str | None = None,
    on_complete_changed_only: bool = False,
    on_complete_unwrap_json: bool = False,
    target_tags: list[str] | None = None,
    fanout_mode: str | None = None,
) -> Job:
    source = await get_owned(session, Source, org_id, source_id)
    if source.archived_at:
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
    parent_job: Job | None = None
    if parent_job_id is not None:
        parent = await get_owned(session, Job, org_id, parent_job_id)
        parent_job = parent
        if parent.source_id != source_id:
            raise ApiError(
                ErrorCode.conflict,
                "A follow-up job must belong to the same source as its parent.",
            )
        existing = await session.scalar(owned(Job, org_id).where(Job.parent_job_id == parent.id))
        if existing is not None:
            if (
                existing.requested_by_user_id is not None
                or existing.status != JobStatus.prepared.value
            ):
                raise _conflict("This job already has a follow-up job.", parent)
            existing.requested_by_user_id = user_id
            existing.start_mode = start_mode.value
            clean_name = _normalize_name(name)
            if clean_name is not None:
                existing.name = clean_name
            if auto_follow_up:
                existing.auto_follow_up = True
            if bundle_id is not None:
                (
                    eff_instr,
                    instr_version,
                    resolved_bundle_id,
                    eff_params,
                ) = await _resolve_job_instruction(
                    session,
                    org_id,
                    source,
                    bundle_id=bundle_id,
                    parameters=parameters,
                )
                existing.instruction = eff_instr
                existing.instruction_version = instr_version
                existing.bundle_id = resolved_bundle_id
                existing.parameters = eff_params
            elif parameters is not None:
                eff_instr, eff_params = _effective_instruction(source.instruction, parameters)
                existing.instruction = eff_instr
                existing.parameters = eff_params
            (
                existing.on_complete_export_format,
                existing.on_complete_storage_target_id,
                existing.on_complete_webhook_url,
                existing.on_complete_webhook_secret_ciphertext,
            ) = _resolve_child_sinks(
                parent,
                export_format=on_complete_export_format,
                storage_target_id=on_complete_storage_target_id,
                webhook_url=on_complete_webhook_url,
                webhook_secret_ciphertext=on_complete_webhook_secret_ciphertext,
                base=existing,
            )
            cleaned = clean_urls(urls) if urls else []
            if cleaned:
                await add_targets(session, existing, cleaned)
            if start:
                await start_job(session, existing)
            else:
                await _maybe_start_follow_up(session, parent, existing)
            return existing
    elif not urls:
        raise ApiError(ErrorCode.invalid_request, "Give at least one endpoint URL.")
    urls = clean_urls(urls) if urls else []
    eff_instr, instr_version, resolved_bundle_id, eff_params = await _resolve_job_instruction(
        session,
        org_id,
        source,
        bundle_id=bundle_id,
        parameters=parameters,
    )
    if parent_job is not None:
        (
            on_complete_export_format,
            on_complete_storage_target_id,
            on_complete_webhook_url,
            on_complete_webhook_secret_ciphertext,
        ) = _resolve_child_sinks(
            parent_job,
            export_format=on_complete_export_format,
            storage_target_id=on_complete_storage_target_id,
            webhook_url=on_complete_webhook_url,
            webhook_secret_ciphertext=on_complete_webhook_secret_ciphertext,
        )
    # The instruction is a bundle reference, from the explicit per-job bundle or the source default.
    job = Job(
        org_id=org_id,
        source_id=source_id,
        parent_job_id=parent_job_id,
        name=_normalize_name(name),
        auto_follow_up=auto_follow_up,
        requested_by_user_id=user_id,
        instruction=eff_instr,
        instruction_version=instr_version,
        bundle_id=resolved_bundle_id,
        start_mode=start_mode.value,
        parameters=eff_params,
        schedule_id=schedule_id,
        on_complete_export_format=on_complete_export_format,
        on_complete_storage_target_id=on_complete_storage_target_id,
        on_complete_webhook_url=on_complete_webhook_url,
        on_complete_webhook_secret_ciphertext=on_complete_webhook_secret_ciphertext,
        on_complete_changed_only=on_complete_changed_only,
        on_complete_unwrap_json=on_complete_unwrap_json,
        target_tags=resolved_tags,
        fanout_mode=resolved_fanout,
    )
    session.add(job)
    await session.flush()
    if urls:
        await add_targets(session, job, urls)
    if start:
        await start_job(session, job)
    return job


async def configure(
    session: AsyncSession,
    job: Job,
    user_id: UUID,
    *,
    name: str | None = None,
    name_set: bool = False,
    start_mode: StartMode | None = None,
    approve: bool | None = None,
    bundle_id: UUID | None = None,
    parameters: dict | None = None,
) -> Job:
    if start_mode is None and approve is None and bundle_id is None and parameters is None:
        if name_set:
            job.name = _normalize_name(name)
        return job
    if job.status != JobStatus.prepared.value:
        raise _conflict("Only a prepared job can be changed.", job)
    if name_set:
        job.name = _normalize_name(name)
    if start_mode is not None:
        job.start_mode = start_mode.value
    if bundle_id is not None:
        source = await get_owned(session, Source, job.org_id, job.source_id)
        eff_params_in = parameters if parameters is not None else (job.parameters or {})
        eff_instr, instr_version, resolved_bundle_id, eff_params = await _resolve_job_instruction(
            session,
            job.org_id,
            source,
            bundle_id=bundle_id,
            parameters=eff_params_in,
        )
        job.instruction = eff_instr
        job.instruction_version = instr_version
        job.bundle_id = resolved_bundle_id
        job.parameters = eff_params
    elif parameters is not None:
        source = await get_owned(session, Source, job.org_id, job.source_id)
        same_as_source = (
            source.instruction is not None
            and job.bundle_id is not None
            and str(job.bundle_id) == str(source.instruction.get("bundle_id"))
        )
        base_instr = (
            source.instruction
            if same_as_source
            else ({**(job.instruction or {}), "params": {}} if job.instruction else None)
        )
        eff_instr, eff_params = _effective_instruction(base_instr, parameters)
        job.parameters = eff_params
        if eff_instr is not None:
            job.instruction = eff_instr
    if approve or start_mode is not None or bundle_id is not None or parameters is not None:
        job.requested_by_user_id = job.requested_by_user_id or user_id
    if job.parent_job_id is not None:
        parent = await get_owned(session, Job, job.org_id, job.parent_job_id)
        await _maybe_start_follow_up(session, parent, job)
    return job


def _normalize_extracted_urls(urls: list[str]) -> list[str]:
    cleaned: list[str] = []
    for raw in urls:
        try:
            cleaned.append(check_url(raw))
        except (ValueError, UnicodeError):
            continue
    return list(dict.fromkeys(cleaned))


async def record_discovered_links(
    session: AsyncSession,
    job: Job,
    attempt_id: UUID,
    discovered_from_url: str,
    urls: list[str],
) -> list[str]:
    """Persist discovered URLs on the parent job for review, deduplicated per job."""
    deduped = _normalize_extracted_urls(urls)
    if not deduped:
        return []
    existing = set(
        await session.scalars(
            select(JobDiscoveredLink.url).where(
                JobDiscoveredLink.org_id == job.org_id,
                JobDiscoveredLink.job_id == job.id,
            )
        )
    )
    for url in deduped:
        if url in existing:
            continue
        session.add(
            JobDiscoveredLink(
                org_id=job.org_id,
                job_id=job.id,
                url=url,
                discovered_from_url=discovered_from_url[:2048],
                source_attempt_id=attempt_id,
            )
        )
        existing.add(url)
    return deduped


async def add_extracted_targets(
    session: AsyncSession, parent: Job, attempt_id: UUID, urls: list[str]
) -> tuple[Job, bool] | None:
    """Attach extracted URLs to a follow-up child only when opted-in or pre-created."""
    deduped = _normalize_extracted_urls(urls)
    if not deduped:
        return None
    follow_up = await session.scalar(
        owned(Job, parent.org_id).where(Job.parent_job_id == parent.id)
    )
    if follow_up is None and not parent.auto_follow_up:
        return None
    if follow_up is not None and follow_up.status == JobStatus.aborted.value:
        return None
    chain_ids = await ancestor_chain_ids(session, parent.org_id, parent)
    if follow_up is None and len(chain_ids) > MAX_DISCOVERY_DEPTH:
        return None
    seen_in_chain = await chain_target_urls(session, parent.org_id, chain_ids)
    candidates = [u for u in deduped if u not in seen_in_chain]
    if not candidates:
        return None
    if follow_up is None:
        fmt, target_id, wh_url, wh_secret = _resolve_child_sinks(parent)
        follow_up = Job(
            org_id=parent.org_id,
            source_id=parent.source_id,
            parent_job_id=parent.id,
            auto_follow_up=parent.auto_follow_up,
            instruction=parent.instruction,
            instruction_version=parent.instruction_version,
            bundle_id=parent.bundle_id,
            parameters=dict(parent.parameters or {}),
            start_mode=StartMode.after_endpoints.value,
            status=JobStatus.prepared.value,
            on_complete_export_format=fmt,
            on_complete_storage_target_id=target_id,
            on_complete_webhook_url=wh_url,
            on_complete_webhook_secret_ciphertext=wh_secret,
            on_complete_changed_only=parent.on_complete_changed_only,
            on_complete_unwrap_json=parent.on_complete_unwrap_json,
            target_tags=list(parent.target_tags or []),
            fanout_mode=parent.fanout_mode or "any_one",
        )
        session.add(follow_up)
        await session.flush()
    existing = set(
        await session.execute(
            select(JobTarget.url, JobTarget.required_tag).where(
                JobTarget.org_id == follow_up.org_id, JobTarget.job_id == follow_up.id
            )
        )
    )
    slot_tags = _slot_tags(follow_up)
    added = False
    for url in candidates:
        for req_tag in slot_tags:
            if (url, req_tag) in existing:
                continue
            session.add(
                JobTarget(
                    org_id=follow_up.org_id,
                    job_id=follow_up.id,
                    url=url,
                    required_tag=req_tag,
                    origin="parsed",
                    parsed_from_attempt_id=attempt_id,
                )
            )
            added = True
    if not added:
        return None
    await evaluate(session, follow_up)
    if (
        follow_up.status == JobStatus.prepared.value
        and follow_up.requested_by_user_id is not None
        and follow_up.start_mode == StartMode.as_they_arrive.value
        and follow_up.instruction is not None
    ):
        await start_job(session, follow_up)
    nudge = follow_up.status in (JobStatus.queued.value, JobStatus.running.value)
    return follow_up, nudge


def _slot_tags(job: Job) -> list[str]:
    if (job.fanout_mode or "any_one") == "per_tag" and job.target_tags:
        return list(job.target_tags)
    return [""]


async def add_targets(session: AsyncSession, job: Job, urls: list[str]) -> int:
    if job.status == JobStatus.aborted.value:
        raise _conflict("An aborted job takes no new endpoints.", job)
    existing = set(
        await session.execute(
            select(JobTarget.url, JobTarget.required_tag).where(
                JobTarget.org_id == job.org_id, JobTarget.job_id == job.id
            )
        )
    )
    slot_tags = _slot_tags(job)
    added = 0
    for url in clean_urls(urls):
        for req_tag in slot_tags:
            if (url, req_tag) in existing:
                continue
            session.add(JobTarget(org_id=job.org_id, job_id=job.id, url=url, required_tag=req_tag))
            existing.add((url, req_tag))
            added += 1
    if added:
        await evaluate(session, job)
    return added


async def remove_target(session: AsyncSession, job: Job, target_id: UUID) -> None:
    target = await get_owned(session, JobTarget, job.org_id, target_id)
    if target.job_id != job.id:
        raise not_found()
    if target.status != "pending" or target.attempts_made:
        raise ApiError(
            ErrorCode.conflict,
            "Only an untried pending endpoint can be removed.",
            details={"state": target.status},
        )
    await session.delete(target)
    await evaluate(session, job)


async def start_job(session: AsyncSession, job: Job) -> None:
    if job.status != JobStatus.prepared.value:
        raise _conflict("Only a prepared job can be started.", job)
    if job.instruction is None:
        raise _conflict("A job cannot start until its source has a bundle.", job)
    if not (await counts(session, job.org_id, job.id)):
        raise _conflict("A job cannot start without endpoints.", job)
    job.status, job.queued_at = JobStatus.queued.value, utcnow()
    await evaluate(session, job)


async def pause(session: AsyncSession, job: Job) -> None:
    """Stops new grants. Requests in flight finish."""
    if job.status not in (JobStatus.queued.value, JobStatus.running.value):
        raise _conflict("Only a queued or running job can be paused.", job)
    job.status = JobStatus.paused.value


async def resume(session: AsyncSession, job: Job) -> None:
    if job.status != JobStatus.paused.value:
        raise _conflict("Only a paused job can be resumed.", job)
    job.status = (JobStatus.running if job.started_at else JobStatus.queued).value
    await evaluate(session, job)


async def abort(session: AsyncSession, job: Job, user_id: UUID) -> list:
    """Drop pending endpoints and tell running attempts to stop."""
    if job.status in TERMINAL:
        raise _conflict("This job has already ended.", job)
    pending = await session.scalars(
        owned(JobTarget, job.org_id).where(
            JobTarget.job_id == job.id, JobTarget.status == "pending"
        )
    )
    for target in pending:
        target.status = "ignored"
    await _finish(session, job, JobStatus.aborted.value)
    running = await session.scalars(
        owned(Attempt, job.org_id).where(Attempt.job_id == job.id, Attempt.status == "running")
    )
    sent = [
        commands.create(
            session,
            job.org_id,
            a.device_id,
            "abort",
            {"attempt_id": str(a.id), "reason": "admin"},
            user_id,
        )
        for a in running
    ]
    trail.record(
        session,
        job.org_id,
        "job_aborted",
        actor_type="user",
        actor_id=user_id,
        object_type="job",
        object_id=job.id,
    )
    await evaluate(session, job)
    return sent


async def _chosen(
    session: AsyncSession,
    job: Job,
    statuses: tuple[str, ...],
    target_ids: list[UUID] | None,
) -> list[JobTarget]:
    query = owned(JobTarget, job.org_id).where(
        JobTarget.job_id == job.id, JobTarget.status.in_(statuses)
    )
    if target_ids is not None:
        query = query.where(JobTarget.id.in_(target_ids))
    return list(await session.scalars(query.order_by(JobTarget.created_at, JobTarget.id)))


async def retry(session: AsyncSession, job: Job, target_ids: list[UUID] | None) -> int:
    """The pilot's choice: each retry becomes a new, attempt.

    With no ids, every failed endpoint. A blocked one is retried only by id.
    """
    if job.status in (JobStatus.aborted.value, JobStatus.prepared.value):
        raise _conflict("This job cannot retry endpoints.", job)
    statuses = ("failed",) if target_ids is None else ("failed", "blocked")
    targets = await _chosen(session, job, statuses, target_ids)
    for target in targets:
        target.status = "pending"
    await evaluate(session, job)
    tally = await counts(session, job.org_id, job.id)
    if not (tally.get("failed") or tally.get("blocked")):
        job.last_error = None
    return len(targets)


async def ignore_failed(session: AsyncSession, job: Job, target_ids: list[UUID] | None) -> int:
    statuses = ("failed",) if target_ids is None else ("failed", "blocked")
    targets = await _chosen(session, job, statuses, target_ids)
    for target in targets:
        target.status = "ignored"
    await evaluate(session, job)
    tally = await counts(session, job.org_id, job.id)
    if not (tally.get("failed") or tally.get("blocked")):
        job.last_error = None
    return len(targets)


async def split_failed(
    session: AsyncSession, job: Job, user_id: UUID, target_ids: list[UUID] | None
) -> Job:
    """A separate, prepared job for failed (or selected blocked) endpoints."""
    statuses = ("failed",) if target_ids is None else ("failed", "blocked")
    targets = await _chosen(session, job, statuses, target_ids)
    if not targets:
        raise _conflict("There are no failed endpoints to move.", job)
    new = Job(
        org_id=job.org_id,
        source_id=job.source_id,
        requested_by_user_id=user_id,
        instruction=job.instruction,
        instruction_version=job.instruction_version,
        bundle_id=job.bundle_id,
    )
    session.add(new)
    await session.flush()
    await add_targets(session, new, [t.url for t in targets])
    for target in targets:
        target.status = "ignored"
    await evaluate(session, job)
    return new
