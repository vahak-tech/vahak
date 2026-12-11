"""The Vahan API under /v1, shaped by vahak-protocol."""

import base64
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import update
from sse_starlette import EventSourceResponse, ServerSentEvent

from vahak.api import deps
from vahak.api.deps import Caller, app_state
from vahak.api.errors import ApiError, not_found, too_many
from vahak.api.netutil import egress_key
from vahak.commercial import alerts
from vahak.ids import utcnow
from vahak.models import (
    Attempt,
    Bundle,
    Device,
    DeviceCommand,
    Heartbeat,
    Job,
    Page,
    PageCopy,
    RelayRequest,
)
from vahak.services import (
    bundles,
    commands,
    grants,
    pairing,
    purges,
    results,
    settings,
    sinks,
    source_state,
    storage,
    tags,
    trail,
)
from vahak.services.access import get_owned, owned
from vahak.services.hub import Message
from vahak.services.nudge import job_available
from vahak.state import AppState
from vahak_protocol.errors import ErrorCode
from vahak_protocol.events import AckStatus, CommandAckRequest, Hello
from vahak_protocol.jobs import (
    RETRY_AFTER_MS_HEADER,
    AttemptResultRequest,
    AttemptResultResponse,
    Grant,
    HeartbeatRequest,
    HeartbeatResponse,
    NextAttemptRequest,
)
from vahak_protocol.pairing import (
    PairingCompleteRequest,
    PairingCompleteResponse,
    PairingRequestRequest,
    PairingRequestResponse,
    ProtocolRange,
    ServerBlock,
    TokenRotateResponse,
)
from vahak_protocol.purge import PurgeAckRequest, PurgedLocalNotice
from vahak_protocol.relay import PageContentUploadResponse, RelayUploadResponse
from vahak_protocol.sandbox import BUNDLE_SIGNATURE_HEADER, PilotKey, key_fingerprint
from vahak_protocol.version import is_compatible

router = APIRouter(prefix="/v1")


def _check_body_version(value: str) -> None:
    if not is_compatible(value, deps.SUPPORTED_MIN, deps.SUPPORTED_MAX):
        raise ApiError(
            ErrorCode.protocol_incompatible,
            "This server does not support that protocol version.",
            details={"min": deps.SUPPORTED_MIN, "max": deps.SUPPORTED_MAX},
        )


async def _pairing_caller(request: Request) -> tuple[str, str]:
    """The two unauthenticated routes. Wrong codes are limited on both."""
    ip = await deps.observed_ip(request)
    key = egress_key(ip)
    wait = app_state(request).limits.pairing_guess.retry_after(key)
    if wait:
        raise too_many(wait)
    return ip, key


@router.post("/pairing/requests", status_code=201, dependencies=[Depends(deps.protocol_version)])
async def pairing_request(body: PairingRequestRequest, request: Request) -> PairingRequestResponse:
    state = app_state(request)
    if state.config.demo_mode:
        raise ApiError(
            "demo_mode",
            "Unsolicited pairing requests are disabled in demo mode.",
            status=403,
        )
    ip, key = await _pairing_caller(request)
    _check_body_version(body.protocol_version)
    wait = state.limits.pairing_request.take(key)
    if wait:
        raise too_many(wait)
    async with state.db.write() as session:
        org_id = UUID(await settings.get(session, settings.DEFAULT_ORG_ID))
        device = await pairing.owner_request(session, org_id, body, ip)
    state.hub.publish(org_id, "pairing_request", device.id)
    return PairingRequestResponse(pairing_request_id=device.id)


@router.post("/pairing/complete", dependencies=[Depends(deps.protocol_version)])
async def pairing_complete(
    body: PairingCompleteRequest, request: Request
) -> PairingCompleteResponse:
    state = app_state(request)
    if state.config.lock_pairing:
        raise ApiError(
            "pairing_locked",
            "Device pairing is locked in demo mode.",
            status=403,
        )
    ip, key = await _pairing_caller(request)
    _check_body_version(body.protocol_version)
    # A turn is taken before the code is looked at, so parallel guesses are limited too.
    wait = state.limits.pairing_guess.claim(key)
    if wait:
        raise too_many(wait)
    try:
        async with state.db.write() as session:
            device, token = await pairing.complete(session, state.keys, body, ip)
            public_key = await settings.get(session, settings.PILOT_PUBLIC_KEY)
    except ApiError as error:
        if error.code == ErrorCode.pairing_code_invalid.value:
            state.limits.pairing_guess.failure(key)
        raise
    finally:
        state.limits.pairing_guess.release(key)
    state.hub.publish(device.org_id, "device", device.id)
    return PairingCompleteResponse(
        device_id=device.id,
        token=token,
        server=ServerBlock(
            heartbeat_interval_s=state.config.heartbeat_interval_s,
            org_id=device.org_id,
            protocol=ProtocolRange(min=deps.SUPPORTED_MIN, max=deps.SUPPORTED_MAX),
        ),
        pilot_key=PilotKey(public_key=public_key, fingerprint=key_fingerprint(public_key))
        if public_key
        else None,
    )


@router.post("/token/rotate")
async def rotate_token(
    request: Request, caller: Caller = Depends(deps.device)
) -> TokenRotateResponse:
    async with app_state(request).db.write() as session:
        device = await get_owned(session, Device, caller.device.org_id, caller.device.id)
        return TokenRotateResponse(token=await pairing.rotate_token(session, device))


@router.post("/attempts/next", response_model=Grant, responses={204: {}})
async def next_attempt(
    body: NextAttemptRequest, request: Request, caller: Caller = Depends(deps.device)
):
    state = app_state(request)
    async with state.db.write() as session:
        device = await get_owned(session, Device, caller.device.org_id, caller.device.id)
        answer = await grants.next_attempt(
            session,
            state.config,
            state.memory,
            device,
            body,
            egress_key(caller.ip),
            utcnow(),
        )
    if isinstance(answer, grants.NoGrant):
        return Response(
            status_code=204, headers={RETRY_AFTER_MS_HEADER: str(answer.retry_after_ms)}
        )
    state.hub.publish(answer.org_id, "attempt", answer.grant.attempt.id)
    state.hub.publish(answer.org_id, "job", answer.grant.job.id)
    if answer.new_source_id:
        async with state.db.read() as session:
            current = await source_state.build(
                session, answer.org_id, answer.new_source_id, egress_key(caller.ip)
            )
        state.hub.send_device(caller.device.id, Message("source_state", current.model_dump_json()))
    return answer.grant


@router.post("/attempts/{attempt_id}/result")
async def attempt_result(
    attempt_id: UUID,
    body: AttemptResultRequest,
    request: Request,
    caller: Caller = Depends(deps.device),
) -> AttemptResultResponse:
    state = app_state(request)
    org_id = caller.device.org_id
    async with state.db.write() as session:
        outcome = await results.apply(
            session,
            state.memory,
            caller.device,
            attempt_id,
            body,
            utcnow(),
        )
    state.hub.publish(org_id, "attempt", attempt_id)
    state.hub.publish(org_id, "job", outcome.job_id)
    if outcome.follow_up_job_id:
        state.hub.publish(org_id, "job", outcome.follow_up_job_id)
        if outcome.follow_up_nudge:
            await job_available(state, org_id)
    if outcome.source_id:
        async with state.db.read() as session:
            await source_state.publish(session, state.hub, org_id, outcome.source_id)
        state.hub.publish(org_id, "host", org_id)
    if outcome.changed_page:
        await alerts.emit_event(
            state,
            org_id,
            "content_changed",
            outcome.changed_page,
            source_id=UUID(outcome.changed_page["source_id"]),
        )
    if outcome.blocked_host:
        await alerts.emit_event(
            state,
            org_id,
            "host_blocked",
            outcome.blocked_host,
            source_id=UUID(outcome.blocked_host["source_id"]),
        )
    if outcome.completed_job:
        ev = "job_completed" if outcome.completed_job["status"] == "completed" else "job_failed"
        await alerts.emit_event(
            state,
            org_id,
            ev,
            outcome.completed_job,
            source_id=UUID(outcome.completed_job["source_id"]),
        )
        sched_id_raw = outcome.completed_job.get("schedule_id")
        if sched_id_raw:
            sched_id = UUID(sched_id_raw)
            state.hub.publish(org_id, "schedule", sched_id)
            state.wake_scheduler()
            if outcome.completed_job["status"] != "completed":
                from vahak.models import JobSchedule

                async with state.db.read() as session:
                    sched_row = await session.get(JobSchedule, sched_id)
                if sched_row is not None:
                    paused_by_fail = (
                        not sched_row.enabled and sched_row.paused_reason == "consecutive_failures"
                    )
                    sched_ev = "schedule_paused" if paused_by_fail else "schedule_failed"
                    await alerts.emit_event(
                        state,
                        org_id,
                        sched_ev,
                        {
                            "schedule_id": str(sched_row.id),
                            "schedule_name": sched_row.name,
                            "source_id": str(sched_row.source_id),
                            "job_id": outcome.completed_job["job_id"],
                            "reason": sched_row.paused_reason or outcome.completed_job["status"],
                            "consecutive_failures": sched_row.consecutive_failures,
                            "error": sched_row.last_error,
                        },
                        source_id=sched_row.source_id,
                    )
        if outcome.completed_job["has_sink"]:
            await sinks.finalize_job_sink(state, org_id, outcome.job_id)
    if outcome.lost:
        # Raised after the commit, so the page record is kept.
        page_id = outcome.response.page_id
        raise ApiError(
            ErrorCode.conflict,
            "The attempt was closed as lost.",
            details={"state": "lost", "page_id": str(page_id) if page_id else None},
        )
    return outcome.response


@router.get("/bundles/{sha256}")
async def get_bundle(sha256: str, request: Request, caller: Caller = Depends(deps.device)):
    """Only the bundle of the job this device is running right now."""
    state = app_state(request)
    org_id = caller.device.org_id
    async with state.db.read() as session:
        row = await session.scalar(
            owned(Bundle, org_id)
            .join(Job, (Job.bundle_id == Bundle.id) & (Job.org_id == Bundle.org_id))
            .join(Attempt, (Attempt.job_id == Job.id) & (Attempt.org_id == Job.org_id))
            .where(
                Bundle.sha256 == sha256,
                Attempt.device_id == caller.device.id,
                Attempt.status == "running",
            )
            .limit(1)
        )
    path = bundles.path_for(state.config, sha256)
    if row is None or not path.exists():
        raise ApiError(ErrorCode.bundle_not_found, "No such bundle for this device.")
    signature = base64.b64encode(row.signature.encode("utf-8")).decode("ascii")
    return Response(
        path.read_bytes(),
        media_type="application/zip",
        headers={BUNDLE_SIGNATURE_HEADER: signature},
    )


@router.post("/heartbeat")
async def heartbeat(
    body: HeartbeatRequest, request: Request, caller: Caller = Depends(deps.device)
) -> HeartbeatResponse:
    state = app_state(request)
    org_id, now = caller.device.org_id, utcnow()
    async with state.db.write() as session:
        device = await get_owned(session, Device, org_id, caller.device.id)
        device.offline_alerted_at = None
        job_id = None
        if body.active_attempt_id:
            job_id = await session.scalar(
                owned(Attempt, org_id)
                .with_only_columns(Attempt.job_id)
                .where(Attempt.id == body.active_attempt_id, Attempt.device_id == device.id)
            )
        session.add(
            Heartbeat(
                org_id=org_id,
                device_id=device.id,
                at=now,
                cpu_percent=body.cpu_percent,
                ram_percent=body.ram_percent,
                active_job_id=job_id,
            )
        )
        capabilities = dict(device.capabilities or {})
        if body.network:
            capabilities["network"] = body.network.model_dump()
        if body.disk_free_bytes is not None:
            capabilities["disk_free_bytes"] = body.disk_free_bytes
        if body.tags is not None:
            try:
                device.tags = tags.normalize_tags(body.tags)
            except ValueError as exc:
                raise ApiError(ErrorCode.invalid_request, str(exc)) from None
        if body.purge_mode:
            device.purge_mode = body.purge_mode.value
        if body.sandbox:
            status = body.sandbox.status.value
            if status == "unknown":
                status = "unavailable"
            if status != device.sandbox_status and status in ("unsafe", "disabled_by_owner"):
                action = "sandbox_unsafe" if status == "unsafe" else "execution_disabled_by_owner"
                trail.record(
                    session,
                    org_id,
                    action,
                    actor_type="device",
                    actor_id=device.id,
                    object_type="device",
                    object_id=device.id,
                )
            device.sandbox_status = status
            device.pinned_key_fingerprint = body.sandbox.pinned_key_fingerprint
            capabilities["sandbox"] = body.sandbox.model_dump(mode="json")
        device.capabilities = capabilities
    paused_now = device.paused
    state.hub.publish(org_id, "device", caller.device.id)
    return HeartbeatResponse(server_time=utcnow(), paused=paused_now)


@router.post("/commands/{command_id}/ack", status_code=204)
async def ack_command(
    command_id: UUID,
    body: CommandAckRequest,
    request: Request,
    caller: Caller = Depends(deps.device),
) -> Response:
    state = app_state(request)
    org_id = caller.device.org_id
    async with state.db.write() as session:
        command = await get_owned(session, DeviceCommand, org_id, command_id)
        if command.device_id != caller.device.id:
            raise not_found()
        if command.status in ("pending", "delivered"):
            if body.status == AckStatus.received:
                command.status = "delivered"
            else:
                # The first final status wins.
                command.status, command.acked_at = "acked", utcnow()
                if command.type == "push_pages":
                    raw_req_id = (command.payload or {}).get("request_id")
                    if raw_req_id:
                        try:
                            req_row = await session.get(RelayRequest, UUID(str(raw_req_id)))
                        except ValueError:
                            req_row = None
                        if (
                            req_row is not None
                            and req_row.org_id == org_id
                            and req_row.status == "pending"
                        ):
                            req_row.status = (
                                "completed" if body.status == AckStatus.completed else "failed"
                            )
                            req_row.completed_at = utcnow()
                if body.status == AckStatus.failed:
                    trail.record(
                        session,
                        org_id,
                        "command_failed",
                        actor_type="device",
                        actor_id=caller.device.id,
                        object_type="command",
                        object_id=command.id,
                        type=command.type,
                        reason=body.detail,
                    )
    state.hub.publish(org_id, "device", caller.device.id)
    return Response(status_code=204)


MAX_PAGE_UPLOAD_BYTES = 64 * 1024 * 1024


@router.post("/relay/{request_id}")
async def upload_relay(
    request_id: UUID,
    request: Request,
    caller: Caller = Depends(deps.device),
) -> RelayUploadResponse:
    """Ephemeral Data Relay upload: verify, stream to waiting admin, store nothing."""
    state = app_state(request)
    org_id = caller.device.org_id
    raw_bytes = await request.body()
    if len(raw_bytes) > MAX_PAGE_UPLOAD_BYTES:
        raise ApiError(ErrorCode.payload_too_large, "Uploaded page exceeds size limit.")

    now = utcnow()
    async with state.db.write() as session:
        req = await get_owned(session, RelayRequest, org_id, request_id)
        if req.device_id != caller.device.id or req.kind != "fetch":
            raise not_found()
        if req.status != "pending":
            raise ApiError(ErrorCode.conflict, "Relay request is no longer pending.")
        if req.expires_at <= now:
            req.status = "expired"
            state.hub.fail_relay(req.id, TimeoutError("Relay request expired."))
            raise ApiError(ErrorCode.gone, "Relay request expired.")

        page = await get_owned(session, Page, org_id, req.page_id)
        digest = storage.verify_page_digest(page, raw_bytes)
        req.status = "completed"
        req.completed_at = now
        device_copies = list(
            await session.scalars(
                owned(PageCopy, org_id).where(
                    PageCopy.page_id == page.id,
                    PageCopy.location == "device",
                    PageCopy.deleted_at.is_(None),
                )
            )
        )
        for c in device_copies:
            c.downloaded_at = now

    state.hub.resolve_relay(request_id, raw_bytes)
    return RelayUploadResponse(received_bytes=len(raw_bytes), content_hash=f"sha256:{digest}")


@router.post("/pages/{page_id}/content")
async def upload_page_content(
    page_id: UUID,
    request: Request,
    caller: Caller = Depends(deps.device),
) -> PageContentUploadResponse:
    """Offload a page's bytes to S3 and/or self-hosted server storage."""
    state = app_state(request)
    org_id = caller.device.org_id
    raw_bytes = await request.body()
    if len(raw_bytes) > MAX_PAGE_UPLOAD_BYTES:
        raise ApiError(ErrorCode.payload_too_large, "Uploaded page exceeds size limit.")

    async with state.db.write() as session:
        page = await get_owned(session, Page, org_id, page_id)
        if page.device_id != caller.device.id:
            raise not_found()
        stored = await storage.offload_page_bytes(
            session, state, page, raw_bytes, require_destination=True
        )
        job_id = page.job_id
        job_row = await get_owned(session, Job, org_id, job_id)
        sink_pending = bool(job_row.completion_sink_pending)

    state.hub.publish(org_id, "job", job_id)
    if sink_pending:
        await sinks.finalize_job_sink(state, org_id, job_id)
    return PageContentUploadResponse(page_id=page_id, stored_locations=stored, deleted_local=False)


@router.post("/purges/{purge_request_id}/ack", status_code=204)
async def ack_purge(
    purge_request_id: UUID,
    body: PurgeAckRequest,
    request: Request,
    caller: Caller = Depends(deps.device),
) -> Response:
    state = app_state(request)
    org_id = caller.device.org_id
    async with state.db.write() as session:
        purge = await purges.ack_purge(
            session,
            org_id=org_id,
            device_id=caller.device.id,
            purge_request_id=purge_request_id,
            deleted_uids=body.deleted_uids,
            missing_uids=body.missing_uids,
        )
    state.hub.publish(org_id, "purge", purge.id)
    return Response(status_code=204)


@router.post("/pages/purged", status_code=204)
async def report_purged(
    body: PurgedLocalNotice,
    request: Request,
    caller: Caller = Depends(deps.device),
) -> Response:
    state = app_state(request)
    org_id = caller.device.org_id
    async with state.db.write() as session:
        count = await purges.mark_local_purged(
            session,
            org_id=org_id,
            device_id=caller.device.id,
            client_uids=body.client_uids,
        )
    if count:
        state.hub.publish(org_id, "device", caller.device.id)
    return Response(status_code=204)


async def _initial_messages(state: AppState, caller: Caller) -> list[Message]:
    org_id, device_id = caller.device.org_id, caller.device.id
    hello = Hello(
        server_time=utcnow(),
        heartbeat_interval_s=state.config.heartbeat_interval_s,
        ping_interval_s=state.config.ping_interval_s,
        protocol=ProtocolRange(min=deps.SUPPORTED_MIN, max=deps.SUPPORTED_MAX),
    )
    messages = [Message("hello", hello.model_dump_json())]
    async with state.db.read() as session:
        assigned = await session.scalar(
            owned(Job, org_id)
            .with_only_columns(Job.source_id)
            .join(Device, (Device.org_id == Job.org_id) & (Device.assigned_job_id == Job.id))
            .where(Device.id == device_id)
        )
        if assigned:
            current = await source_state.build(session, org_id, assigned, caller.egress)
            messages.append(Message("source_state", current.model_dump_json()))
        outstanding = await commands.outstanding(session, org_id, device_id)
    return messages + [commands.message(row) for row in outstanding]


@router.get("/events")
async def events(request: Request, caller: Caller = Depends(deps.device)):
    state = app_state(request)
    device_id = caller.device.id
    # Opened before the backlog is read, so nothing falls between the two.
    stream = state.hub.open_device(device_id)
    backlog = await _initial_messages(state, caller)

    async def feed():
        try:
            pending = list(backlog)
            while True:
                message = pending.pop(0) if pending else await stream.queue.get()
                if message is None or stream.closed:
                    return
                yield ServerSentEvent(data=message.data, event=message.event)
                if message.command_id:
                    async with state.db.write() as session:
                        await session.execute(
                            update(DeviceCommand)
                            .where(
                                DeviceCommand.id == message.command_id,
                                DeviceCommand.org_id == caller.device.org_id,
                                DeviceCommand.status == "pending",
                            )
                            .values(status="delivered")
                        )
        finally:
            state.hub.drop_device(device_id, stream)
            state.hub.publish(caller.device.org_id, "device", device_id)

    state.hub.publish(caller.device.org_id, "device", device_id)
    return EventSourceResponse(
        feed(),
        ping=state.config.ping_interval_s,
        ping_message_factory=lambda: ServerSentEvent(comment="ping"),
    )
