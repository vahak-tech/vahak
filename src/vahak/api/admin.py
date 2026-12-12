"""The dashboard API under /api. The router-level guard covers every route in it."""

import asyncio
import base64
from collections import defaultdict
from datetime import timedelta
from typing import Any, Literal
from urllib.parse import unquote
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sse_starlette import EventSourceResponse, ServerSentEvent

from vahak import recipes, signing
from vahak.api import deps, views
from vahak.api.deps import Admin, app_state
from vahak.api.errors import ApiError, not_found
from vahak.auth import sessions
from vahak.commercial import alerts, mcp, require_feature
from vahak.ids import new_id, utcnow
from vahak.models import (
    AlertChannel,
    AlertDelivery,
    Attempt,
    Bundle,
    Device,
    Event,
    Export,
    Heartbeat,
    Job,
    JobTarget,
    Page,
    PageCopy,
    PairingCode,
    PurgeRequest,
    RateLimitState,
    RelayRequest,
    Source,
    SourceRateLimit,
    StorageTarget,
)
from vahak.services import (
    bundles,
    commands,
    diff,
    exports,
    jobs,
    pairing,
    purges,
    rate_limits,
    seeds,
    settings,
    sinks,
    source_state,
    storage,
    tags,
    trail,
)
from vahak.services.access import get_owned, owned
from vahak.services.nudge import job_available
from vahak.services.psl import registrable_domain, to_ascii
from vahak.services.urls import check_url, host_of
from vahak_protocol.common import (
    BlockPolicy,
    CommandType,
    Scope,
    StartMode,
    StorageMode,
    UtcDatetime,
)
from vahak_protocol.errors import ErrorCode
from vahak_protocol.relay import FetchPagePayload
from vahak_protocol.sandbox import BUNDLE_SIGNATURE_HEADER, BundleRef

router = APIRouter(prefix="/api", dependencies=[Depends(deps.admin)])
Who = Depends(deps.admin)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewPairingCode(Strict):
    device_name: str = Field(min_length=1, max_length=100)


def _checked_url(value: str) -> str:
    return check_url(value)


class NewSource(Strict):
    name: str = Field(min_length=1, max_length=200)
    base_url: str
    block_policy: BlockPolicy = BlockPolicy.auto
    store_on_server: bool = False
    storage_target_id: UUID | None = None
    storage_mode: StorageMode | None = None
    storage_interval: int | None = Field(default=None, ge=30, le=86_400)
    target_tags: list[str] = Field(default_factory=list, max_length=20)
    fanout_mode: Literal["any_one", "per_tag"] = "any_one"

    _url = field_validator("base_url")(_checked_url)


class SourceChange(Strict):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    bundle_id: UUID | None = None
    params: dict | None = None
    base_url: str | None = None
    block_policy: BlockPolicy | None = None
    store_on_server: bool | None = None
    storage_target_id: UUID | None = None
    storage_mode: StorageMode | None = None
    storage_interval: int | None = Field(default=None, ge=30, le=86_400)
    target_tags: list[str] | None = Field(default=None, max_length=20)
    fanout_mode: Literal["any_one", "per_tag"] | None = None

    @field_validator("base_url")
    @classmethod
    def _url(cls, value):
        return None if value is None else check_url(value)


class NewStorageTarget(Strict):
    name: str = Field(min_length=1, max_length=120)
    endpoint_url: str = Field(min_length=1, max_length=512)
    region: str = Field(min_length=1, max_length=64)
    bucket: str = Field(min_length=1, max_length=255)
    prefix: str = Field(default="", max_length=255)
    access_key_id: str = Field(min_length=1, max_length=256)
    secret_access_key: str = Field(min_length=1, max_length=512)


class StorageTargetChange(Strict):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    endpoint_url: str | None = Field(default=None, min_length=1, max_length=512)
    region: str | None = Field(default=None, min_length=1, max_length=64)
    bucket: str | None = Field(default=None, min_length=1, max_length=255)
    prefix: str | None = Field(default=None, max_length=255)
    access_key_id: str | None = Field(default=None, min_length=1, max_length=256)
    secret_access_key: str | None = Field(default=None, min_length=1, max_length=512)


class PushPagesInput(Strict):
    delete_after: bool = False


class NewExport(Strict):
    job_id: UUID | None = None
    source_id: UUID | None = None
    format: Literal["zip", "jsonl", "csv"] = "zip"
    storage_target_id: UUID | None = None
    changed_only: bool = False
    unwrap_json: bool = False


class NewPurge(Strict):
    scope: Literal["page", "job", "source", "device"]
    target_id: UUID
    include_offloaded: bool = False
    force: bool = False


class RateRuleInput(Strict):
    scope: Scope
    name: str = Field(min_length=1, max_length=253)
    min_interval_ms: int = Field(ge=0, le=3_600_000)
    max_concurrency: int = Field(ge=1, le=20)


class NewJob(Strict):
    source_id: UUID
    urls: list[str] = Field(default_factory=list, max_length=10_000)
    start: bool = True
    name: str | None = Field(default=None, max_length=200)
    auto_follow_up: bool = False
    parent_job_id: UUID | None = None
    start_mode: StartMode = StartMode.after_endpoints
    parameters: dict | None = None
    on_complete_export_format: Literal["zip", "jsonl", "csv"] | None = None
    on_complete_storage_target_id: UUID | None = None
    on_complete_webhook_url: str | None = Field(default=None, max_length=2048)
    on_complete_webhook_secret: str | None = Field(default=None, max_length=512)
    on_complete_changed_only: bool = False
    on_complete_unwrap_json: bool = False
    target_tags: list[str] | None = Field(default=None, max_length=20)
    fanout_mode: Literal["any_one", "per_tag"] | None = None


class SeedDiscoverRequest(Strict):
    url: str | None = Field(default=None, max_length=2048)
    xml: str | None = Field(default=None, max_length=2_000_000)
    filter_contains: str = Field(default="", max_length=256)
    limit: int = Field(default=500, ge=1, le=2000)


class NewAlertChannel(Strict):
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["webhook", "slack", "discord", "email"]
    events: list[str] = Field(min_length=1, max_length=20)
    source_id: UUID | None = None
    endpoint_url: str | None = Field(default=None, max_length=2048)
    secret: str | None = Field(default=None, max_length=512)
    config: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True


class AlertChannelChange(Strict):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    enabled: bool | None = None
    events: list[str] | None = Field(default=None, min_length=1, max_length=20)
    source_id: UUID | None = None
    endpoint_url: str | None = Field(default=None, max_length=2048)
    secret: str | None = Field(default=None, max_length=512)
    config: dict[str, Any] | None = None


class JobChange(Strict):
    name: str | None = Field(default=None, max_length=200)
    start_mode: StartMode | None = None
    approve: bool | None = None
    parameters: dict | None = None


class DeviceChange(Strict):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    assigned_job_id: UUID | None = None
    tags: list[str] | None = Field(default=None, max_length=20)


class RotatePilotKeyInput(Strict):
    new_public_key: str = Field(min_length=1, max_length=128)
    signature: str = Field(min_length=1, max_length=256)
    issued_at: UtcDatetime


class NewTargets(Strict):
    urls: list[str] = Field(min_length=1, max_length=10_000)


class Chosen(Strict):
    target_ids: list[UUID] | None = Field(default=None, max_length=10_000)


class Unblock(Strict):
    host: str = Field(min_length=1, max_length=253)
    egress_ip: str = Field(min_length=1, max_length=80)


# --- pairing -----------------------------------------------------------------


@router.get("/pairing-codes")
async def list_codes(request: Request, who: Admin = Who):
    if who.user.read_only:
        return {"codes": []}
    async with app_state(request).db.read() as session:
        rows = await session.execute(
            select(PairingCode, Device.name)
            .join(
                Device, (Device.org_id == PairingCode.org_id) & (Device.id == PairingCode.device_id)
            )
            .where(PairingCode.org_id == who.org_id)
            .order_by(PairingCode.created_at.desc(), PairingCode.id.desc())
        )
        return {"codes": [views.pairing_code(code, name) for code, name in rows]}


@router.post("/pairing-codes", status_code=201)
async def create_code(body: NewPairingCode, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        row, code = await pairing.admin_create(
            session, state.keys, who.org_id, who.user.id, body.device_name.strip()
        )
        device = await get_owned(session, Device, who.org_id, row.device_id)
        trail.record(
            session,
            who.org_id,
            "pairing_code_created",
            actor_type="user",
            actor_id=who.user.id,
            object_type="device",
            object_id=device.id,
        )
        # The only time the code is ever shown.
        view = {**views.pairing_code(row, device.name), "code": code}
    state.hub.publish(who.org_id, "device", device.id)
    return view


@router.post("/pairing-codes/{code_id}/revoke", status_code=204)
async def revoke_code(code_id: UUID, request: Request, who: Admin = Who):
    async with app_state(request).db.write() as session:
        row = await pairing.revoke_code(session, who.org_id, code_id)
        trail.record(
            session,
            who.org_id,
            "pairing_code_revoked",
            actor_type="user",
            actor_id=who.user.id,
            object_type="device",
            object_id=row.device_id,
        )
    app_state(request).hub.publish(who.org_id, "device", row.device_id)
    return Response(status_code=204)


@router.post("/pairing-codes/{code_id}/rotate", status_code=201)
async def rotate_code(code_id: UUID, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        row, code = await pairing.rotate_code(session, state.keys, who.org_id, who.user.id, code_id)
        device = await get_owned(session, Device, who.org_id, row.device_id)
        trail.record(
            session,
            who.org_id,
            "pairing_code_rotated",
            actor_type="user",
            actor_id=who.user.id,
            object_type="device",
            object_id=device.id,
        )
        view = {**views.pairing_code(row, device.name), "code": code}
    state.hub.publish(who.org_id, "device", device.id)
    return view


@router.get("/pairing-requests")
async def list_requests(request: Request, who: Admin = Who):
    if who.user.read_only:
        return {"requests": []}
    async with app_state(request).db.read() as session:
        waiting = await pairing.awaiting_approval(session, who.org_id)
        return {"requests": [views.pairing_request(d) for d in waiting]}


@router.post("/pairing-requests/{request_id}/approve", status_code=201)
async def approve_request(request_id: UUID, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        row, code = await pairing.approve(session, state.keys, who.org_id, who.user.id, request_id)
        device = await get_owned(session, Device, who.org_id, row.device_id)
        trail.record(
            session,
            who.org_id,
            "pairing_approved",
            actor_type="user",
            actor_id=who.user.id,
            object_type="device",
            object_id=device.id,
        )
        view = {
            **views.pairing_code(row, device.name),
            "code": code,
            "send_to": device.owner_contact,
        }
    state.hub.publish(who.org_id, "pairing_request", device.id)
    return view


# --- devices -----------------------------------------------------------------


async def _device_views(
    request: Request, session, org_id: UUID, rows: list[Device], *, read_only: bool = False
):
    state = app_state(request)
    running = await session.execute(
        select(Attempt.device_id, Attempt.id, Attempt.job_id, JobTarget.url)
        .join(JobTarget, (JobTarget.org_id == Attempt.org_id) & (JobTarget.id == Attempt.target_id))
        .where(Attempt.org_id == org_id, Attempt.status == "running")
    )
    current = {r.device_id: {"attempt_id": r.id, "job_id": r.job_id, "url": r.url} for r in running}
    after = timedelta(seconds=state.config.offline_after_s)
    return [
        views.device(
            d,
            online_after=after,
            connected=state.hub.is_connected(d.id),
            paused=d.paused,
            current=current.get(d.id),
            read_only=read_only,
        )
        for d in rows
    ]


@router.get("/devices")
async def list_devices(request: Request, who: Admin = Who):
    async with app_state(request).db.read() as session:
        rows = list(
            await session.scalars(owned(Device, who.org_id).order_by(Device.created_at, Device.id))
        )
        return {
            "devices": await _device_views(
                request, session, who.org_id, rows, read_only=who.user.read_only
            )
        }


@router.get("/devices/{device_id}")
async def get_device(device_id: UUID, request: Request, who: Admin = Who):
    async with app_state(request).db.read() as session:
        row = await get_owned(session, Device, who.org_id, device_id)
        return (
            await _device_views(request, session, who.org_id, [row], read_only=who.user.read_only)
        )[0]


@router.patch("/devices/{device_id}")
async def patch_device(device_id: UUID, body: DeviceChange, request: Request, who: Admin = Who):
    state = app_state(request)
    changed = False
    nudge = False
    async with state.db.write() as session:
        row = await get_owned(session, Device, who.org_id, device_id)
        if body.name is not None:
            clean = body.name.strip()
            if not clean:
                raise ApiError("invalid_request", "Device name cannot be empty.", status=400)
            if clean != row.name:
                row.name = clean
                changed = True
        if "assigned_job_id" in body.model_fields_set:
            if body.assigned_job_id is None:
                if row.assigned_job_id is not None:
                    row.assigned_job_id = None
                    changed = True
            else:
                if row.status != "paired":
                    raise ApiError(
                        "conflict",
                        "Only paired devices can be assigned to a job.",
                        status=409,
                        details={"state": row.status},
                    )
                job_row = await get_owned(session, Job, who.org_id, body.assigned_job_id)
                if job_row.status not in ("prepared", "queued", "running", "paused"):
                    raise ApiError(
                        "conflict",
                        f"A {job_row.status} job cannot be assigned.",
                        status=409,
                        details={"state": job_row.status},
                    )
                if row.assigned_job_id != job_row.id:
                    row.assigned_job_id = job_row.id
                    changed = True
                nudge = job_row.status in ("queued", "running")
        if "tags" in body.model_fields_set:
            try:
                normalized = tags.normalize_tags(body.tags)
            except ValueError as exc:
                raise ApiError("invalid_request", str(exc), status=400) from None
            if list(row.tags or []) != normalized:
                row.tags = normalized
                changed = True
        if changed:
            trail.record(
                session,
                who.org_id,
                "device_updated",
                actor_type="user",
                actor_id=who.user.id,
                object_type="device",
                object_id=row.id,
            )
        view = (await _device_views(request, session, who.org_id, [row]))[0]
    if changed:
        state.hub.publish(who.org_id, "device", device_id)
    if nudge:
        await job_available(state, who.org_id)
    return view


@router.post("/pilot-key/rotate")
async def rotate_pilot_key(body: RotatePilotKeyInput, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        try:
            new_fp, cmd_rows = await signing.apply_key_rotation(
                session,
                who.org_id,
                body.new_public_key,
                body.signature,
                body.issued_at,
                user_id=who.user.id,
            )
        except signing.SigningError as problem:
            raise ApiError("invalid_signature", str(problem), status=400) from None
    commands.push(state.hub, cmd_rows)
    state.hub.publish(who.org_id, "pilot_key", None)
    return {"fingerprint": new_fp, "commands_queued": len(cmd_rows)}


@router.get("/devices/{device_id}/heartbeats")
async def device_heartbeats(
    device_id: UUID,
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
    since_hours: int = Query(default=48, ge=1, le=168),
    who: Admin = Who,
):
    cutoff = utcnow() - timedelta(hours=since_hours)
    async with app_state(request).db.read() as session:
        await get_owned(session, Device, who.org_id, device_id)
        rows = list(
            await session.scalars(
                owned(Heartbeat, who.org_id)
                .where(Heartbeat.device_id == device_id, Heartbeat.at >= cutoff)
                .order_by(Heartbeat.at.desc(), Heartbeat.id.desc())
                .limit(limit)
            )
        )
        return {"heartbeats": [views.heartbeat(r) for r in rows]}


@router.post("/devices/{device_id}/revoke", status_code=204)
async def revoke_device(device_id: UUID, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        await pairing.revoke_device(session, who.org_id, who.user.id, device_id)
    state.hub.close_device(device_id)
    state.hub.publish(who.org_id, "device", device_id)
    return Response(status_code=204)


async def _switch(device_id: UUID, command_type: str, request: Request, who: Admin):
    state = app_state(request)
    async with state.db.write() as session:
        device = await get_owned(session, Device, who.org_id, device_id)
        if device.status != "paired":
            raise ApiError(
                "conflict",
                "The device is not paired.",
                status=409,
                details={"state": device.status},
            )
        device.paused = command_type == "pause"
        row = commands.create(session, who.org_id, device_id, command_type, {}, who.user.id)
        trail.record(
            session,
            who.org_id,
            f"device_{command_type}",
            actor_type="user",
            actor_id=who.user.id,
            object_type="device",
            object_id=device_id,
        )
    commands.push(state.hub, [row])
    state.hub.publish(who.org_id, "device", device_id)
    return Response(status_code=204)


@router.post("/devices/{device_id}/pause", status_code=204)
async def pause_device(device_id: UUID, request: Request, who: Admin = Who):
    return await _switch(device_id, "pause", request, who)


@router.post("/devices/{device_id}/resume", status_code=204)
async def resume_device(device_id: UUID, request: Request, who: Admin = Who):
    return await _switch(device_id, "resume", request, who)


# --- sources and rate limits ---------------------------------------------------


def _params(source: Source) -> dict:
    return (source.instruction or {}).get("params", {})


def _link_bundle(source: Source, bundle: Bundle, params: dict) -> None:
    """The source's default instruction: new jobs copy it, running jobs keep theirs."""
    ref = BundleRef(
        bundle_id=bundle.id,
        sha256=bundle.sha256,
        version=bundle.version,
        entrypoint=bundle.manifest["entrypoint"],
        params=params,
    )
    source.instruction = ref.model_dump(mode="json")
    source.instruction_version = bundle.version


async def _source_view(session, org_id: UUID, row: Source) -> dict:
    return views.source(row, await source_state.source_rules(session, org_id, row.id))


@router.get("/sources")
async def list_sources(request: Request, who: Admin = Who):
    async with app_state(request).db.read() as session:
        rows = await session.scalars(
            owned(Source, who.org_id)
            .where(Source.archived_at.is_(None))
            .order_by(Source.name, Source.id)
        )
        return {"sources": [await _source_view(session, who.org_id, r) for r in list(rows)]}


async def _validate_source_storage(
    session,
    org_id: UUID,
    *,
    storage_target_id: UUID | None,
    storage_mode: str | None,
) -> str | None:
    if storage_target_id is not None:
        await storage.get_active_target(session, org_id, storage_target_id)
        return storage_mode or StorageMode.reactive.value
    return None


@router.post("/sources", status_code=201)
async def create_source(body: NewSource, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        mode = await _validate_source_storage(
            session,
            who.org_id,
            storage_target_id=body.storage_target_id,
            storage_mode=body.storage_mode.value if body.storage_mode else None,
        )
        try:
            src_tags = tags.normalize_tags(body.target_tags)
        except ValueError as exc:
            raise ApiError("invalid_request", str(exc), status=400) from None
        row = Source(
            org_id=who.org_id,
            name=body.name.strip(),
            base_url=body.base_url,
            block_policy=body.block_policy.value,
            store_on_server=body.store_on_server,
            storage_target_id=body.storage_target_id,
            storage_mode=mode,
            storage_interval=body.storage_interval,
            target_tags=src_tags,
            fanout_mode=body.fanout_mode,
        )
        session.add(row)
        await session.flush()
        view = await _source_view(session, who.org_id, row)
    state.hub.publish(who.org_id, "source", row.id)
    return view


@router.get("/sources/{source_id}")
async def get_source(source_id: UUID, request: Request, who: Admin = Who):
    async with app_state(request).db.read() as session:
        row = await get_owned(session, Source, who.org_id, source_id)
        return await _source_view(session, who.org_id, row)


@router.patch("/sources/{source_id}")
async def change_source(source_id: UUID, body: SourceChange, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        row = await get_owned(session, Source, who.org_id, source_id)
        changes = body.model_dump(exclude_none=True, mode="json")
        changes.pop("bundle_id", None)
        params = changes.pop("params", None)
        changes.pop("target_tags", None)
        if "target_tags" in body.model_fields_set:
            try:
                row.target_tags = tags.normalize_tags(body.target_tags)
            except ValueError as exc:
                raise ApiError("invalid_request", str(exc), status=400) from None
        if "storage_target_id" in body.model_fields_set and body.storage_target_id is None:
            row.storage_target_id = None
            row.storage_mode = None
        if "storage_interval" in body.model_fields_set and body.storage_interval is None:
            row.storage_interval = None
        for name, value in changes.items():
            setattr(row, name, value)
        row.storage_mode = await _validate_source_storage(
            session,
            who.org_id,
            storage_target_id=row.storage_target_id,
            storage_mode=row.storage_mode,
        )
        if body.bundle_id is not None:
            bundle = await get_owned(session, Bundle, who.org_id, body.bundle_id)
            _link_bundle(row, bundle, params if params is not None else _params(row))
        elif params is not None:
            if row.instruction is None:
                raise ApiError(ErrorCode.conflict, "Choose a bundle before setting its parameters.")
            ref = BundleRef.model_validate(row.instruction)
            row.instruction = ref.model_copy(update={"params": params}).model_dump(mode="json")
        view = await _source_view(session, who.org_id, row)
    state.hub.publish(who.org_id, "source", row.id)
    return view


@router.post("/sources/{source_id}/push-pages")
async def push_source_pages(
    source_id: UUID,
    body: PushPagesInput,
    request: Request,
    who: Admin = Who,
):
    state = app_state(request)
    async with state.db.write() as session:
        source = await get_owned(session, Source, who.org_id, source_id)
        if source.storage_target_id is None and not source.store_on_server:
            raise ApiError(
                ErrorCode.conflict,
                "Configure an S3 storage target or server storage on this source first.",
            )
        pages = list(
            await session.scalars(
                select(Page)
                .join(Job, (Job.org_id == Page.org_id) & (Job.id == Page.job_id))
                .where(Page.org_id == who.org_id, Job.source_id == source.id)
            )
        )
        cmds = await storage.queue_push_for_pages(
            session,
            org_id=who.org_id,
            pages=pages,
            delete_after=body.delete_after,
            user_id=who.user.id,
            only_missing_destination=source,
        )
    if cmds:
        commands.push(state.hub, cmds)
    return {"commands_queued": len(cmds)}


@router.get("/bundles/recipes")
async def list_bundle_recipes():
    return {"recipes": [r.to_view() for r in recipes.list_recipes()]}


@router.post("/seeds/discover")
async def discover_seed_urls(body: SeedDiscoverRequest, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.read() as session:
        return await seeds.discover_seeds(
            session,
            state,
            url=body.url,
            xml=body.xml,
            filter_contains=body.filter_contains,
            limit=body.limit,
        )


@router.get("/bundles")
async def list_bundles(request: Request, who: Admin = Who):
    async with app_state(request).db.read() as session:
        rows = await session.scalars(
            owned(Bundle, who.org_id).order_by(Bundle.created_at.desc(), Bundle.id)
        )
        return {"bundles": [bundles.view(r) for r in list(rows)]}


@router.post("/bundles", status_code=201)
async def upload_bundle(request: Request, who: Admin = Who):
    """The archive is the body. Its name and signature travel in headers."""
    state = app_state(request)
    try:
        envelope = base64.b64decode(request.headers.get(BUNDLE_SIGNATURE_HEADER, ""), validate=True)
        envelope_text = envelope.decode("utf-8")
    except ValueError:
        raise ApiError(
            ErrorCode.invalid_request, f"The {BUNDLE_SIGNATURE_HEADER} header is not readable."
        ) from None
    name = unquote(request.headers.get("X-Vahak-Bundle-Name", ""))
    async with state.db.write() as session:
        row = await bundles.add(
            session,
            state.config,
            who.org_id,
            who.user.id,
            name,
            await request.body(),
            envelope_text,
        )
        trail.record(
            session,
            who.org_id,
            "bundle_added",
            actor_type="user",
            actor_id=who.user.id,
            object_type="bundle",
            object_id=row.id,
            sha256=row.sha256,
        )
        view = bundles.view(row)
    state.hub.publish(who.org_id, "bundle", row.id)
    return view


@router.post("/sources/{source_id}/archive", status_code=204)
async def archive_source(source_id: UUID, request: Request, who: Admin = Who):
    async with app_state(request).db.write() as session:
        row = await get_owned(session, Source, who.org_id, source_id)
        live = await session.scalar(
            owned(Job, who.org_id)
            .where(Job.source_id == source_id, Job.status.in_(("queued", "running", "paused")))
            .limit(1)
        )
        if live:
            raise ApiError("conflict", "The source has jobs that have not ended.", status=409)
        row.archived_at = row.archived_at or utcnow()
    app_state(request).hub.publish(who.org_id, "source", row.id)
    return Response(status_code=204)


def _rule_name(scope: Scope, name: str) -> str:
    def bad(problem: str):
        return ApiError(
            "invalid_request",
            "The request is not valid.",
            status=400,
            details={"fields": [{"field": "name", "problem": problem}]},
        )

    try:
        name = to_ascii(name)
    except UnicodeError:
        raise bad("not a valid host name") from None
    if not name or any(c in name for c in "/:@?# ") or name.startswith("."):
        raise bad("give a host name only, without a scheme, port or path")
    if scope == Scope.registrable_domain and registrable_domain(name) != name:
        raise bad(f"the registrable domain here is {registrable_domain(name)}")
    return name


@router.put("/sources/{source_id}/rate-limits")
async def put_rate_limit(source_id: UUID, body: RateRuleInput, request: Request, who: Admin = Who):
    """Create the rule for this scope and name, or change it."""
    state = app_state(request)
    name = _rule_name(body.scope, body.name)
    async with state.db.write() as session:
        row = await get_owned(session, Source, who.org_id, source_id)
        rule = await session.scalar(
            owned(SourceRateLimit, who.org_id).where(
                SourceRateLimit.source_id == source_id,
                SourceRateLimit.scope == body.scope.value,
                SourceRateLimit.name == name,
            )
        )
        if rule is None:
            rule = SourceRateLimit(
                org_id=who.org_id, source_id=source_id, scope=body.scope.value, name=name
            )
            session.add(rule)
        rule.min_interval_ms = body.min_interval_ms
        rule.max_concurrency = body.max_concurrency
        await session.flush()
        view = await _source_view(session, who.org_id, row)
    async with state.db.read() as session:
        await source_state.publish(session, state.hub, who.org_id, source_id)
    return view


@router.delete("/sources/{source_id}/rate-limits/{rule_id}", status_code=204)
async def delete_rate_limit(source_id: UUID, rule_id: UUID, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        rule = await get_owned(session, SourceRateLimit, who.org_id, rule_id)
        if rule.source_id != source_id:
            raise not_found()
        await session.delete(rule)
    async with state.db.read() as session:
        await source_state.publish(session, state.hub, who.org_id, source_id)
    return Response(status_code=204)


async def _org_egresses(session, org_id: UUID) -> list[str]:
    rows = await session.scalars(
        select(Attempt.egress_ip).where(Attempt.org_id == org_id).distinct()
    )
    return list(rows)


async def _org_hosts(session, org_id: UUID, egress: str) -> set[str]:
    """Every host this org's own requests reached from an address, redirects included."""
    rows = await session.execute(
        select(JobTarget.url, Page.final_url)
        .select_from(Attempt)
        .join(
            JobTarget,
            (JobTarget.org_id == Attempt.org_id) & (JobTarget.id == Attempt.target_id),
        )
        .outerjoin(Page, (Page.org_id == Attempt.org_id) & (Page.attempt_id == Attempt.id))
        .where(Attempt.org_id == org_id, Attempt.egress_ip == egress)
        .distinct()
    )
    return {host_of(url) for pair in rows for url in pair if url}


async def _shared_with_another_org(session, org_id: UUID, host: str, egress: str) -> bool:
    # Looks across orgs on purpose, and answers only yes or no.
    others = await session.scalars(
        select(Attempt.org_id)
        .where(Attempt.egress_ip == egress, Attempt.org_id != org_id)
        .distinct()
    )
    for other in list(others):
        if host in await _org_hosts(session, other, egress):
            return True
    return False


@router.get("/rate-state")
async def rate_state(request: Request, who: Admin = Who):
    """Hosts that are backing off or blocked on an IP this org has used.

    With several orgs on one server, only the hosts this org itself has requested.
    """
    now = utcnow()
    state_of_app = app_state(request)
    async with state_of_app.db.read() as session:
        rows = await session.scalars(
            select(RateLimitState).where(
                RateLimitState.egress_ip.in_(await _org_egresses(session, who.org_id)),
                RateLimitState.backoff_until > now,
            )
        )
        entries = []
        mine: dict[str, set[str]] = {}
        shared_ips: dict[str, bool] = {}
        for row in list(rows):
            if row.egress_ip not in shared_ips:
                shared_ips[row.egress_ip] = (
                    await session.scalar(
                        select(Attempt.org_id)
                        .where(Attempt.egress_ip == row.egress_ip, Attempt.org_id != who.org_id)
                        .limit(1)
                    )
                    is not None
                )
            if shared_ips[row.egress_ip]:
                if row.egress_ip not in mine:
                    mine[row.egress_ip] = await _org_hosts(session, who.org_id, row.egress_ip)
                if row.name not in mine[row.egress_ip]:
                    continue
            state, until = rate_limits.condition(row, now)
            entries.append(
                {
                    "host": row.name,
                    "egress_ip": (
                        views.mask_ip(row.egress_ip) if who.user.read_only else row.egress_ip
                    ),
                    "state": state,
                    "backoff_until": until,
                }
            )
        return {"entries": entries}


@router.post("/rate-state/unblock", status_code=204)
async def unblock(body: Unblock, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        if body.egress_ip not in await _org_egresses(session, who.org_id):
            raise not_found()
        row = await rate_limits.entry(session, "host", body.host, body.egress_ip)
        if row is None:
            raise not_found()
        other_org_on_ip = (
            await session.scalar(
                select(Attempt.org_id)
                .where(Attempt.egress_ip == body.egress_ip, Attempt.org_id != who.org_id)
                .limit(1)
            )
            is not None
        )
        if other_org_on_ip:
            if body.host not in await _org_hosts(session, who.org_id, body.egress_ip):
                raise not_found()
            if await _shared_with_another_org(session, who.org_id, body.host, body.egress_ip):
                raise ApiError(
                    ErrorCode.conflict,
                    "Another organisation behind this address uses this host, "
                    "so the block cannot be lifted here.",
                )
        row.backoff_until = None
        await rate_limits.reset_refusals(session, state.memory, body.host, body.egress_ip)
        trail.record(
            session,
            who.org_id,
            "host_unblocked",
            actor_type="user",
            actor_id=who.user.id,
            host=body.host,
            egress_ip=body.egress_ip,
        )
        urls = await session.execute(
            select(JobTarget.url, Job.source_id)
            .join(Job, (Job.org_id == JobTarget.org_id) & (Job.id == JobTarget.job_id))
            .where(JobTarget.org_id == who.org_id, JobTarget.status.in_(("pending", "running")))
        )
        source_ids = {source_id for url, source_id in urls if host_of(url) == body.host}
    async with state.db.read() as session:
        for source_id in source_ids:
            await source_state.publish(session, state.hub, who.org_id, source_id)
    state.hub.publish(who.org_id, "host", who.org_id)
    await job_available(state, who.org_id)
    return Response(status_code=204)


# --- jobs --------------------------------------------------------------------


async def _job_view(session, org_id: UUID, row: Job, *, read_only: bool = False) -> dict:
    source = await get_owned(session, Source, org_id, row.source_id)
    discovered_count, requests_count, first_target_url, follow_up_job_id = await jobs.job_extras(
        session, org_id, row.id
    )
    return views.job(
        row,
        source.name,
        await jobs.counts(session, org_id, row.id),
        read_only=read_only,
        discovered_count=discovered_count,
        requests_count=requests_count,
        first_target_url=first_target_url,
        follow_up_job_id=follow_up_job_id,
    )


@router.get("/jobs")
async def list_jobs(
    request: Request,
    status: str | None = None,
    source_id: UUID | None = None,
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    who: Admin = Who,
):
    async with app_state(request).db.read() as session:
        base = owned(Job, who.org_id)
        if status is not None:
            base = base.where(Job.status == status)
        if source_id is not None:
            base = base.where(Job.source_id == source_id)
        total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
        rows = list(
            await session.scalars(
                base.order_by(Job.created_at.desc(), Job.id.desc()).offset(offset).limit(limit)
            )
        )
        return {
            "jobs": [
                await _job_view(session, who.org_id, r, read_only=who.user.read_only) for r in rows
            ],
            "total": total,
            "limit": limit,
            "offset": offset,
        }


async def _announce(request: Request, org_id: UUID, job_id: UUID, *, nudge: bool = False):
    state = app_state(request)
    state.hub.publish(org_id, "job", job_id)
    if nudge:
        await job_available(state, org_id)


@router.post("/jobs", status_code=201)
async def create_job(body: NewJob, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        clean_webhook = await sinks.validate_sink_fields(
            session,
            state,
            who.org_id,
            fmt=body.on_complete_export_format,
            storage_target_id=body.on_complete_storage_target_id,
            webhook_url=body.on_complete_webhook_url,
        )
        secret_cipher = (
            state.keys.encrypt_secret(body.on_complete_webhook_secret)
            if body.on_complete_webhook_secret
            else None
        )
        row = await jobs.create(
            session,
            who.org_id,
            who.user.id,
            body.source_id,
            body.urls,
            start=body.start,
            name=body.name,
            auto_follow_up=body.auto_follow_up,
            parent_job_id=body.parent_job_id,
            start_mode=body.start_mode,
            parameters=body.parameters,
            on_complete_export_format=body.on_complete_export_format,
            on_complete_storage_target_id=body.on_complete_storage_target_id,
            on_complete_webhook_url=clean_webhook,
            on_complete_webhook_secret_ciphertext=secret_cipher,
            on_complete_changed_only=body.on_complete_changed_only,
            on_complete_unwrap_json=body.on_complete_unwrap_json,
            target_tags=body.target_tags,
            fanout_mode=body.fanout_mode,
        )
        trail.record(
            session,
            who.org_id,
            "job_created",
            actor_type="user",
            actor_id=who.user.id,
            object_type="job",
            object_id=row.id,
        )
        view = await _job_view(session, who.org_id, row)
    await _announce(request, who.org_id, row.id, nudge=body.start)
    return view


@router.get("/jobs/{job_id}")
async def get_job(
    job_id: UUID,
    request: Request,
    target_status: str | None = None,
    targets_limit: int = Query(default=500, ge=1, le=2000),
    targets_offset: int = Query(default=0, ge=0),
    attempts_limit: int = Query(default=500, ge=1, le=2000),
    attempts_offset: int = Query(default=0, ge=0),
    discovered_limit: int = Query(default=500, ge=1, le=2000),
    discovered_offset: int = Query(default=0, ge=0),
    who: Admin = Who,
):
    async with app_state(request).db.read() as session:
        row = await get_owned(session, Job, who.org_id, job_id)
        t_q = owned(JobTarget, who.org_id).where(JobTarget.job_id == job_id)
        if target_status is not None:
            t_q = t_q.where(JobTarget.status == target_status)
        targets = list(
            await session.scalars(
                t_q.order_by(JobTarget.created_at, JobTarget.id)
                .offset(targets_offset)
                .limit(targets_limit)
            )
        )
        attempts = await session.execute(
            select(Attempt, JobTarget.url, Device.name)
            .join(
                JobTarget,
                (JobTarget.org_id == Attempt.org_id) & (JobTarget.id == Attempt.target_id),
            )
            .join(Device, (Device.org_id == Attempt.org_id) & (Device.id == Attempt.device_id))
            .where(Attempt.org_id == who.org_id, Attempt.job_id == job_id)
            .order_by(Attempt.started_at.desc(), Attempt.id.desc())
            .offset(attempts_offset)
            .limit(attempts_limit)
        )
        discovered_links, _ = await jobs.list_discovered_links(
            session, row, limit=discovered_limit, offset=discovered_offset
        )
        return {
            **await _job_view(session, who.org_id, row, read_only=who.user.read_only),
            "targets": [views.target(t) for t in targets],
            "attempts": [
                views.attempt(a, url, name, read_only=who.user.read_only)
                for a, url, name in attempts
            ],
            "discovered_links": discovered_links,
        }


@router.get("/jobs/{job_id}/discovered")
async def get_job_discovered(
    job_id: UUID,
    request: Request,
    limit: int = Query(default=500, ge=1, le=2000),
    offset: int = Query(default=0, ge=0),
    who: Admin = Who,
):
    async with app_state(request).db.read() as session:
        row = await get_owned(session, Job, who.org_id, job_id)
        items, total = await jobs.list_discovered_links(session, row, limit=limit, offset=offset)
        return {
            "discovered_links": items,
            "total": total,
            "limit": limit,
            "offset": offset,
        }


@router.patch("/jobs/{job_id}")
async def patch_job(job_id: UUID, body: JobChange, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        row = await get_owned(session, Job, who.org_id, job_id)
        was_prepared = row.status == "prepared"
        await jobs.configure(
            session,
            row,
            who.user.id,
            name=body.name,
            name_set="name" in body.model_fields_set,
            start_mode=body.start_mode,
            approve=body.approve,
            parameters=body.parameters,
        )
        view = await _job_view(session, who.org_id, row)
        nudged = was_prepared and row.status in ("queued", "running")
    await _announce(request, who.org_id, job_id, nudge=nudged)
    return view


@router.post("/jobs/{job_id}/targets")
async def add_targets(job_id: UUID, body: NewTargets, request: Request, who: Admin = Who):
    async with app_state(request).db.write() as session:
        row = await get_owned(session, Job, who.org_id, job_id)
        added = await jobs.add_targets(session, row, body.urls)
    await _announce(request, who.org_id, job_id, nudge=added > 0)
    return {"added": added}


@router.delete("/jobs/{job_id}/targets/{target_id}", status_code=204)
async def delete_target(job_id: UUID, target_id: UUID, request: Request, who: Admin = Who):
    async with app_state(request).db.write() as session:
        row = await get_owned(session, Job, who.org_id, job_id)
        await jobs.remove_target(session, row, target_id)
    await _announce(request, who.org_id, job_id)
    return Response(status_code=204)


async def _change_job(request: Request, who: Admin, job_id: UUID, change, *, nudge: bool = False):
    state = app_state(request)
    async with state.db.write() as session:
        row = await get_owned(session, Job, who.org_id, job_id)
        sent = await change(session, row)
        view = await _job_view(session, who.org_id, row)
    if isinstance(sent, list):
        commands.push(state.hub, sent)
    await _announce(request, who.org_id, job_id, nudge=nudge)
    return view


@router.post("/jobs/{job_id}/start")
async def start_job(job_id: UUID, request: Request, who: Admin = Who):
    return await _change_job(request, who, job_id, jobs.start_job, nudge=True)


@router.post("/jobs/{job_id}/pause")
async def pause_job(job_id: UUID, request: Request, who: Admin = Who):
    return await _change_job(request, who, job_id, jobs.pause)


@router.post("/jobs/{job_id}/resume")
async def resume_job(job_id: UUID, request: Request, who: Admin = Who):
    return await _change_job(request, who, job_id, jobs.resume, nudge=True)


@router.post("/jobs/{job_id}/abort")
async def abort_job(job_id: UUID, request: Request, who: Admin = Who):
    return await _change_job(request, who, job_id, lambda s, j: jobs.abort(s, j, who.user.id))


@router.post("/jobs/{job_id}/retry-failed")
async def retry_failed(job_id: UUID, body: Chosen, request: Request, who: Admin = Who):
    return await _change_job(
        request, who, job_id, lambda s, j: jobs.retry(s, j, body.target_ids), nudge=True
    )


@router.post("/jobs/{job_id}/ignore-failed")
async def ignore_failed(job_id: UUID, body: Chosen, request: Request, who: Admin = Who):
    return await _change_job(
        request, who, job_id, lambda s, j: jobs.ignore_failed(s, j, body.target_ids)
    )


@router.post("/jobs/{job_id}/split-failed", status_code=201)
async def split_failed(job_id: UUID, body: Chosen, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        row = await get_owned(session, Job, who.org_id, job_id)
        new = await jobs.split_failed(session, row, who.user.id, body.target_ids)
        view = await _job_view(session, who.org_id, new)
    await _announce(request, who.org_id, job_id)
    await _announce(request, who.org_id, new.id)
    return view


@router.post("/jobs/{job_id}/push-pages")
async def push_job_pages(
    job_id: UUID,
    body: PushPagesInput,
    request: Request,
    who: Admin = Who,
):
    state = app_state(request)
    async with state.db.write() as session:
        job = await get_owned(session, Job, who.org_id, job_id)
        source = await get_owned(session, Source, who.org_id, job.source_id)
        if source.storage_target_id is None and not source.store_on_server:
            raise ApiError(
                ErrorCode.conflict,
                "Configure an S3 storage target or server storage on this job's source first.",
            )
        pages = list(await session.scalars(owned(Page, who.org_id).where(Page.job_id == job.id)))
        cmds = await storage.queue_push_for_pages(
            session,
            org_id=who.org_id,
            pages=pages,
            delete_after=body.delete_after,
            user_id=who.user.id,
            only_missing_destination=source,
        )
    if cmds:
        commands.push(state.hub, cmds)
    return {"commands_queued": len(cmds)}


# --- storage targets, exports and purges -------------------------------------


@router.get("/storage-targets")
async def list_storage_targets(
    request: Request,
    include_archived: bool = False,
    who: Admin = Who,
):
    async with app_state(request).db.read() as session:
        q = owned(StorageTarget, who.org_id)
        if not include_archived:
            q = q.where(StorageTarget.archived_at.is_(None))
        rows = list(await session.scalars(q.order_by(StorageTarget.name, StorageTarget.id)))
        return {"targets": [views.storage_target(r, read_only=who.user.read_only) for r in rows]}


@router.post("/storage-targets", status_code=201)
async def create_storage_target(body: NewStorageTarget, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        row = await storage.create_target(
            session,
            state,
            org_id=who.org_id,
            name=body.name,
            endpoint_url=body.endpoint_url,
            region=body.region,
            bucket=body.bucket,
            access_key_id=body.access_key_id,
            secret_access_key=body.secret_access_key,
            prefix=body.prefix,
        )
        await session.flush()
        trail.record(
            session,
            who.org_id,
            "storage_target_created",
            actor_type="user",
            actor_id=who.user.id,
            object_type="storage_target",
            object_id=row.id,
            bucket=row.bucket,
        )
        view = views.storage_target(row)
    state.hub.publish(who.org_id, "storage_target", row.id)
    return view


@router.patch("/storage-targets/{target_id}")
async def update_storage_target(
    target_id: UUID,
    body: StorageTargetChange,
    request: Request,
    who: Admin = Who,
):
    state = app_state(request)
    async with state.db.write() as session:
        target = await storage.get_active_target(session, who.org_id, target_id)
        await storage.update_target(
            session,
            state,
            target,
            name=body.name,
            endpoint_url=body.endpoint_url,
            region=body.region,
            bucket=body.bucket,
            prefix=body.prefix,
            access_key_id=body.access_key_id,
            secret_access_key=body.secret_access_key,
        )
        view = views.storage_target(target)
    state.hub.publish(who.org_id, "storage_target", target_id)
    return view


@router.post("/storage-targets/{target_id}/test")
async def test_storage_target(target_id: UUID, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.read() as session:
        target = await storage.get_active_target(session, who.org_id, target_id)
        await storage.verify_target(session, state, target)
    return {"ok": True}


@router.post("/storage-targets/{target_id}/archive", status_code=204)
async def archive_storage_target(target_id: UUID, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        target = await storage.get_active_target(session, who.org_id, target_id)
        in_use = await session.scalar(
            owned(Source, who.org_id)
            .where(Source.storage_target_id == target_id, Source.archived_at.is_(None))
            .limit(1)
        )
        if in_use is not None:
            raise ApiError(
                ErrorCode.conflict,
                "An active source still uses this storage target.",
            )
        target.archived_at = utcnow()
    state.hub.publish(who.org_id, "storage_target", target_id)
    return Response(status_code=204)


@router.get("/exports")
async def list_exports(request: Request, who: Admin = Who):
    async with app_state(request).db.read() as session:
        rows = list(
            await session.scalars(
                owned(Export, who.org_id)
                .order_by(Export.created_at.desc(), Export.id.desc())
                .limit(100)
            )
        )
        return {"exports": [views.export_row(r) for r in rows]}


@router.post("/exports", status_code=201)
async def create_export(body: NewExport, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        row = await exports.create_export(
            session,
            state,
            org_id=who.org_id,
            user_id=who.user.id,
            fmt=body.format,
            job_id=body.job_id,
            source_id=body.source_id,
            storage_target_id=body.storage_target_id,
            changed_only=body.changed_only,
            unwrap_json=body.unwrap_json,
        )
        trail.record(
            session,
            who.org_id,
            "export_created",
            actor_type="user",
            actor_id=who.user.id,
            object_type="export",
            object_id=row.id,
            format=row.format,
            total_pages=row.total_pages,
        )
        view = views.export_row(row)
    state.hub.publish(who.org_id, "export", row.id)
    return view


@router.get("/exports/{export_id}/download")
async def download_export(export_id: UUID, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.read() as session:
        row = await get_owned(session, Export, who.org_id, export_id)
        data, media_type, filename = await exports.read_export_bytes(session, state, row)
    return Response(
        data,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/purges")
async def list_purges(request: Request, who: Admin = Who):
    async with app_state(request).db.read() as session:
        rows = list(
            await session.scalars(
                owned(PurgeRequest, who.org_id)
                .order_by(PurgeRequest.created_at.desc(), PurgeRequest.id.desc())
                .limit(100)
            )
        )
        return {"purges": [views.purge_row(r) for r in rows]}


@router.post("/purges", status_code=201)
async def create_purge(body: NewPurge, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        purge, cmds = await purges.create_purge(
            session,
            state,
            org_id=who.org_id,
            user_id=who.user.id,
            scope=body.scope,
            target_id=body.target_id,
            include_offloaded=body.include_offloaded,
            force=body.force,
        )
        trail.record(
            session,
            who.org_id,
            "purge_requested",
            actor_type="user",
            actor_id=who.user.id,
            object_type="purge",
            object_id=purge.id,
            scope=purge.scope,
            total_requested=purge.total_requested,
        )
        view = views.purge_row(purge)
    if cmds:
        commands.push(state.hub, cmds)
    state.hub.publish(who.org_id, "purge", purge.id)
    return view


# --- pages, the trail and the live feed ---------------------------------------


def _detect_media_type(
    page_id: UUID, raw_bytes: bytes, *, filename_hint: str | None = None
) -> tuple[str, str]:
    if filename_hint:
        low = filename_hint.lower()
        if low.endswith(".md"):
            return "text/markdown; charset=utf-8", filename_hint
        if low.endswith(".json"):
            return "application/json; charset=utf-8", filename_hint
        if low.endswith((".html", ".htm")):
            return "text/html; charset=utf-8", filename_hint
        if low.endswith(".png"):
            return "image/png", filename_hint
        if low.endswith((".jpg", ".jpeg")):
            return "image/jpeg", filename_hint
        if low.endswith(".pdf"):
            return "application/pdf", filename_hint
        if low.endswith(".txt"):
            return "text/plain; charset=utf-8", filename_hint
    if raw_bytes.startswith(b"PK\x03\x04"):
        return "application/zip", f"page-{page_id}.zip"
    stripped = raw_bytes.lstrip()
    if stripped.startswith((b"{", b"[")):
        return "application/json; charset=utf-8", f"page-{page_id}.json"
    if stripped.lower().startswith((b"<!doctype", b"<html")):
        return "text/html; charset=utf-8", f"page-{page_id}.html"
    return "application/octet-stream", f"page-{page_id}.bin"


async def _load_page_bytes_or_relay(
    request: Request, who: Admin, page: Page, *, timeout: float
) -> bytes:
    state = app_state(request)
    async with state.db.read() as session:
        offloaded = await storage.load_offloaded_bytes(session, state, page)
        if offloaded is not None:
            return offloaded

        dev_copy = await session.scalar(
            owned(PageCopy, who.org_id).where(
                PageCopy.page_id == page.id,
                PageCopy.location == "device",
                PageCopy.deleted_at.is_(None),
            )
        )
        if dev_copy is None or not page.client_uid:
            raise ApiError(
                ErrorCode.gone,
                "Page content is no longer available on the device or in offloaded storage.",
            )
        device = await get_owned(session, Device, who.org_id, page.device_id)
        if device.revoked_at is not None or not state.hub.is_connected(device.id):
            raise ApiError(
                ErrorCode.unavailable,
                "Device holding this page is offline.",
            )
        client_uid = page.client_uid
        device_id = device.id

    req_id = new_id()
    fut = state.hub.open_relay(req_id)
    now = utcnow()
    try:
        async with state.db.write() as session:
            req = RelayRequest(
                id=req_id,
                org_id=who.org_id,
                device_id=device_id,
                page_id=page.id,
                kind="fetch",
                status="pending",
                created_by_user_id=who.user.id,
                expires_at=now + timedelta(seconds=max(int(timeout) + 5, 30)),
                created_at=now,
            )
            session.add(req)
            cmd = commands.create(
                session,
                who.org_id,
                device_id,
                CommandType.fetch_page.value,
                FetchPagePayload(
                    request_id=req_id, page_id=page.id, client_uid=client_uid
                ).model_dump(mode="json"),
                user_id=who.user.id,
            )
        commands.push(state.hub, [cmd])
        return await asyncio.wait_for(fut, timeout=timeout)
    except asyncio.TimeoutError:
        async with state.db.write() as session:
            row = await session.get(RelayRequest, req_id)
            if row is not None and row.status == "pending":
                row.status = "expired"
        raise ApiError(
            ErrorCode.unavailable,
            "Timed out waiting for the device to upload the requested page.",
        ) from None
    except TimeoutError as exc:
        raise ApiError(ErrorCode.unavailable, str(exc)) from None
    finally:
        state.hub.drop_relay(req_id)


@router.get("/pages")
async def list_pages(
    request: Request,
    job_id: UUID | None = None,
    source_id: UUID | None = None,
    http_status: int | None = None,
    changed: bool | None = None,
    required_tag: str | None = None,
    url_contains: str | None = None,
    limit: int = Query(default=500, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    who: Admin = Who,
):
    async with app_state(request).db.read() as session:
        q = owned(Page, who.org_id)
        if job_id is not None:
            await get_owned(session, Job, who.org_id, job_id)
            q = q.where(Page.job_id == job_id)
        if source_id is not None:
            await get_owned(session, Source, who.org_id, source_id)
            q = q.join(Job, (Job.org_id == Page.org_id) & (Job.id == Page.job_id)).where(
                Job.source_id == source_id
            )
        if http_status is not None:
            q = q.where(Page.http_status == http_status)
        if changed is not None:
            q = q.where(Page.changed.is_(changed))
        if required_tag is not None:
            q = q.where(Page.required_tag == required_tag.strip().lower())
        if url_contains:
            q = q.where(Page.url.contains(url_contains))
        total = await session.scalar(select(func.count()).select_from(q.subquery())) or 0
        rows = list(
            await session.scalars(
                q.order_by(Page.fetched_at.desc(), Page.id.desc()).offset(offset).limit(limit)
            )
        )
        copies_by_page: dict[UUID, list[PageCopy]] = defaultdict(list)
        if rows:
            copy_rows = list(
                await session.scalars(
                    owned(PageCopy, who.org_id).where(PageCopy.page_id.in_([r.id for r in rows]))
                )
            )
            for c in copy_rows:
                copies_by_page[c.page_id].append(c)
        return {
            "pages": [views.page(r, copies_by_page.get(r.id, [])) for r in rows],
            "total": total,
            "limit": limit,
            "offset": offset,
        }


@router.get("/pages/{page_id}/content")
async def get_page_content(
    page_id: UUID,
    request: Request,
    download: bool = False,
    file: str | None = None,
    timeout_s: float = 30.0,
    who: Admin = Who,
):
    """Fetch offloaded content from server/S3, or relay live from the Vahan."""
    state = app_state(request)
    timeout = max(0.5, min(timeout_s, 60.0))

    async with state.db.read() as session:
        page = await get_owned(session, Page, who.org_id, page_id)
    raw_bytes = await _load_page_bytes_or_relay(request, who, page, timeout=timeout)
    if file is not None:
        artifacts = diff.unpack_page_artifacts(raw_bytes)
        if artifacts is None or file not in artifacts:
            raise not_found()
        raw_bytes = artifacts[file]
    media_type, filename = _detect_media_type(page.id, raw_bytes, filename_hint=file)
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'} if download else {}
    return Response(raw_bytes, media_type=media_type, headers=headers)


@router.get("/pages/{page_id}/diff")
async def get_page_diff(
    page_id: UUID,
    request: Request,
    context: int = Query(default=3, ge=0, le=20),
    timeout_s: float = 30.0,
    who: Admin = Who,
):
    """Return unified text diff and structured JSON key delta vs previous version."""
    state = app_state(request)
    timeout = max(0.5, min(timeout_s, 60.0))
    async with state.db.read() as session:
        page = await get_owned(session, Page, who.org_id, page_id)
        prev_page = (
            await get_owned(session, Page, who.org_id, page.previous_page_id)
            if page.previous_page_id is not None
            else None
        )
    curr_raw: bytes | None = None
    prev_raw: bytes | None = None
    if prev_page is not None:
        try:
            curr_raw = await _load_page_bytes_or_relay(request, who, page, timeout=timeout)
        except ApiError:
            curr_raw = None
        try:
            prev_raw = await _load_page_bytes_or_relay(request, who, prev_page, timeout=timeout)
        except ApiError:
            prev_raw = None
    async with state.db.read() as session:
        return await diff.compute_page_diff(
            session,
            state,
            org_id=who.org_id,
            page_id=page_id,
            context=context,
            current_bytes=curr_raw,
            previous_bytes=prev_raw,
        )


@router.get("/trail")
async def activity_trail(
    request: Request,
    action: str | None = None,
    object_type: str | None = None,
    object_id: UUID | None = None,
    since: UtcDatetime | None = None,
    until: UtcDatetime | None = None,
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    who: Admin = Who,
):
    async with app_state(request).db.read() as session:
        q = owned(Event, who.org_id)
        if action is not None:
            parts = [a.strip() for a in action.split(",") if a.strip()]
            if len(parts) == 1:
                q = q.where(Event.action == parts[0])
            elif parts:
                q = q.where(Event.action.in_(parts))
        if object_type is not None:
            q = q.where(Event.object_type == object_type)
        if object_id is not None:
            q = q.where(Event.object_id == object_id)
        if since is not None:
            q = q.where(Event.at >= since)
        if until is not None:
            q = q.where(Event.at <= until)
        total = await session.scalar(select(func.count()).select_from(q.subquery())) or 0
        rows = list(
            await session.scalars(
                q.order_by(Event.at.desc(), Event.id.desc()).offset(offset).limit(limit)
            )
        )
        return {
            "events": [views.event(r, read_only=who.user.read_only) for r in rows],
            "total": total,
            "limit": limit,
            "offset": offset,
        }


@router.get("/events")
async def live_feed(request: Request, who: Admin = Who):
    """Says what changed. The dashboard then reads it through the routes above."""
    state = app_state(request)
    stream = state.hub.open_dashboard(who.org_id)
    every = state.config.feed_recheck_s

    async def feed():
        loop = asyncio.get_running_loop()
        checked = loop.time()
        try:
            yield ServerSentEvent(data="{}", event="hello")
            while True:
                message, quiet = None, False
                try:
                    message = await asyncio.wait_for(stream.queue.get(), every)
                except asyncio.TimeoutError:
                    quiet = True
                if message is None and not quiet:
                    return  # the server closed the feed
                if loop.time() - checked >= every:
                    # Signed out, expired or reset: say nothing more.
                    if not await sessions.resolve(state.db, who.token, touch=False):
                        return
                    checked = loop.time()
                if message is not None:
                    yield ServerSentEvent(data=message.data, event=message.event)
        finally:
            state.hub.drop_dashboard(who.org_id, stream)

    return EventSourceResponse(
        feed(),
        ping=state.config.ping_interval_s,
        ping_message_factory=lambda: ServerSentEvent(comment="ping"),
    )


# --- alerts (Pro+) -----------------------------------------------------------

ProAlerts = Depends(require_feature("alerts_webhooks"))
ProMcp = Depends(require_feature("mcp_server"))


@router.get("/alerts", dependencies=[ProAlerts])
async def list_alerts(request: Request, who: Admin = Who):
    async with app_state(request).db.read() as session:
        rows = list(
            await session.scalars(
                owned(AlertChannel, who.org_id).order_by(AlertChannel.created_at.desc())
            )
        )
        return {"alerts": [views.alert_channel(r, read_only=who.user.read_only) for r in rows]}


@router.post("/alerts", status_code=201, dependencies=[ProAlerts])
async def create_alert(body: NewAlertChannel, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        row = await alerts.create_channel(
            session,
            state,
            org_id=who.org_id,
            user_id=who.user.id,
            name=body.name,
            kind=body.kind,
            events=body.events,
            source_id=body.source_id,
            endpoint_url=body.endpoint_url,
            secret=body.secret,
            config=body.config,
            enabled=body.enabled,
        )
        trail.record(
            session,
            who.org_id,
            "alert_channel_created",
            actor_type="user",
            actor_id=who.user.id,
            object_type="alert",
            object_id=row.id,
            kind=row.kind,
        )
        view = views.alert_channel(row)
    state.hub.publish(who.org_id, "alert", row.id)
    return view


@router.get("/alerts/{channel_id}", dependencies=[ProAlerts])
async def get_alert(channel_id: UUID, request: Request, who: Admin = Who):
    async with app_state(request).db.read() as session:
        row = await get_owned(session, AlertChannel, who.org_id, channel_id)
        deliveries = list(
            await session.scalars(
                owned(AlertDelivery, who.org_id)
                .where(AlertDelivery.channel_id == channel_id)
                .order_by(AlertDelivery.created_at.desc(), AlertDelivery.id.desc())
                .limit(50)
            )
        )
        return {
            **views.alert_channel(row, read_only=who.user.read_only),
            "deliveries": [
                views.alert_delivery(d, read_only=who.user.read_only) for d in deliveries
            ],
        }


@router.patch("/alerts/{channel_id}", dependencies=[ProAlerts])
async def patch_alert(
    channel_id: UUID, body: AlertChannelChange, request: Request, who: Admin = Who
):
    state = app_state(request)
    async with state.db.write() as session:
        row = await get_owned(session, AlertChannel, who.org_id, channel_id)
        if body.name is not None:
            clean = body.name.strip()
            if not clean:
                raise ApiError(ErrorCode.invalid_request, "Alert channel name cannot be empty.")
            row.name = clean
        if body.enabled is not None:
            row.enabled = body.enabled
        if body.events is not None:
            row.events = alerts.validate_events(body.events)
        if "source_id" in body.model_fields_set:
            if body.source_id is not None:
                await get_owned(session, Source, who.org_id, body.source_id)
            row.source_id = body.source_id
        if body.endpoint_url is not None and row.kind in ("webhook", "slack", "discord"):
            allow_private = bool(await settings.get(session, settings.ALLOW_PRIVATE_STORAGE))
            row.endpoint_url = alerts.validate_webhook_url(
                body.endpoint_url, allow_private=allow_private, state=state
            )
        if "secret" in body.model_fields_set:
            row.secret_ciphertext = state.keys.encrypt_secret(body.secret) if body.secret else None
        if body.config is not None:
            row.config = dict(body.config)
        view = views.alert_channel(row)
    state.hub.publish(who.org_id, "alert", channel_id)
    return view


@router.post("/alerts/{channel_id}/test", dependencies=[ProAlerts])
async def test_alert_channel(channel_id: UUID, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.read() as session:
        await get_owned(session, AlertChannel, who.org_id, channel_id)
    deliveries = await alerts.emit_event(
        state,
        who.org_id,
        "job_completed",
        {"job_id": str(new_id()), "total_pages": 1, "test": True},
        channel_id=channel_id,
    )
    return {"delivery": views.alert_delivery(deliveries[0]) if deliveries else None}


@router.delete("/alerts/{channel_id}", status_code=204, dependencies=[ProAlerts])
async def delete_alert(channel_id: UUID, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        row = await get_owned(session, AlertChannel, who.org_id, channel_id)
        for dl in await session.scalars(
            owned(AlertDelivery, who.org_id).where(AlertDelivery.channel_id == channel_id)
        ):
            await session.delete(dl)
        await session.delete(row)
    state.hub.publish(who.org_id, "alert", channel_id)
    return Response(status_code=204)


# --- MCP HTTP endpoint -------------------------------------------------------


@router.post("/mcp", dependencies=[ProMcp])
async def mcp_rpc(body: dict[str, Any], request: Request, who: Admin = Who):
    state = app_state(request)
    resp = await mcp.handle_message(
        state,
        who.org_id,
        who.user.id,
        body,
        read_only=who.user.read_only,
        nudge=lambda: job_available(state, who.org_id),
    )
    if resp is None:
        return Response(status_code=204)
    return resp
