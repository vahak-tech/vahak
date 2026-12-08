"""Coordinated local Vahan purge requests and optional offloaded copy deletion."""

from __future__ import annotations

from collections import defaultdict
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from vahak.api.errors import ApiError, not_found
from vahak.ids import new_id, utcnow
from vahak.models import (
    Device,
    DeviceCommand,
    Job,
    Page,
    PageBody,
    PageCopy,
    PurgeRequest,
    Source,
    StorageTarget,
)
from vahak.services import commands, s3, settings, storage
from vahak.services.access import get_owned, owned
from vahak.services.s3 import EndpointBlockedError, S3Error
from vahak.state import AppState
from vahak_protocol.common import CommandType, PurgeStatus
from vahak_protocol.errors import ErrorCode
from vahak_protocol.purge import PurgePagesPayload


async def _resolve_pages(
    session: AsyncSession, org_id: UUID, scope: str, target_id: UUID
) -> list[Page]:
    if scope == "page":
        page = await get_owned(session, Page, org_id, target_id)
        if page is None:
            raise not_found()
        return [page]
    if scope == "job":
        job = await get_owned(session, Job, org_id, target_id)
        if job is None:
            raise not_found()
        return list(await session.scalars(owned(Page, org_id).where(Page.job_id == job.id)))
    if scope == "source":
        source = await get_owned(session, Source, org_id, target_id)
        if source is None:
            raise not_found()
        return list(
            await session.scalars(
                select(Page)
                .join(Job, Job.id == Page.job_id)
                .where(Page.org_id == org_id, Job.org_id == org_id, Job.source_id == source.id)
            )
        )
    if scope == "device":
        device = await get_owned(session, Device, org_id, target_id)
        if device is None:
            raise not_found()
        return list(await session.scalars(owned(Page, org_id).where(Page.device_id == device.id)))
    raise ApiError(ErrorCode.invalid_request, f"Unsupported purge scope: {scope}")


async def create_purge(
    session: AsyncSession,
    state: AppState,
    *,
    org_id: UUID,
    user_id: UUID | None,
    scope: str,
    target_id: UUID,
    include_offloaded: bool = False,
    force: bool = False,
) -> tuple[PurgeRequest, list[DeviceCommand]]:
    pages = await _resolve_pages(session, org_id, scope, target_id)
    if not pages:
        raise ApiError(ErrorCode.conflict, "No pages found for the requested purge scope.")

    page_ids = [p.id for p in pages]
    copies = list(
        await session.scalars(
            owned(PageCopy, org_id).where(
                PageCopy.page_id.in_(page_ids),
                PageCopy.deleted_at.is_(None),
            )
        )
    )
    by_page: dict[UUID, list[PageCopy]] = defaultdict(list)
    for c in copies:
        by_page[c.page_id].append(c)

    # Safety check: refuse deleting sole local device copy unless include_offloaded or force is set.
    if not include_offloaded and not force:
        unbacked = 0
        for p in pages:
            p_copies = by_page.get(p.id, [])
            has_device = any(c.location == "device" for c in p_copies)
            has_offload = any(
                c.location in ("s3", "server") and c.status == "stored" for c in p_copies
            )
            if has_device and not has_offload:
                unbacked += 1
        if unbacked:
            raise ApiError(
                ErrorCode.conflict,
                f"{unbacked} page(s) have not been offloaded yet; "
                "offload first or pass force=true.",
                details={"unbacked_pages": unbacked},
            )

    now = utcnow()
    purge_id = new_id()
    device_pages_by_dev: dict[UUID, list[Page]] = defaultdict(list)
    offloaded_copies: list[PageCopy] = []
    target_page_ids: set[UUID] = set()

    for p in pages:
        p_copies = by_page.get(p.id, [])
        if any(c.location == "device" for c in p_copies) and p.client_uid:
            device_pages_by_dev[p.device_id].append(p)
            target_page_ids.add(p.id)
        if include_offloaded:
            for c in p_copies:
                if c.location in ("s3", "server"):
                    offloaded_copies.append(c)
                    target_page_ids.add(p.id)

    if not target_page_ids:
        raise ApiError(ErrorCode.conflict, "All matching copies have already been purged.")

    purge = PurgeRequest(
        id=purge_id,
        org_id=org_id,
        scope=scope,
        target_id=target_id,
        status=PurgeStatus.pending.value,
        include_offloaded=include_offloaded,
        total_requested=len(target_page_ids),
        deleted_count=0,
        created_by_user_id=user_id,
        created_at=now,
    )
    session.add(purge)
    await session.flush()

    offload_deleted = 0
    if include_offloaded and offloaded_copies:
        allow_private = bool(await settings.get(session, settings.ALLOW_PRIVATE_STORAGE))
        server_page_ids: list[UUID] = []
        s3_targets: dict[UUID, StorageTarget] = {}
        for c in offloaded_copies:
            if c.location == "server":
                server_page_ids.append(c.page_id)
            elif c.location == "s3" and c.storage_target_id and c.object_key:
                target = s3_targets.get(c.storage_target_id)
                if target is None:
                    target = await session.get(StorageTarget, c.storage_target_id)
                    if target is not None:
                        s3_targets[c.storage_target_id] = target
                if target is not None and target.org_id == org_id:
                    try:
                        await s3.delete_object(
                            storage.target_to_creds(target, state),
                            c.object_key,
                            allow_private=allow_private,
                            transport=state.s3_transport,
                        )
                    except EndpointBlockedError as exc:
                        raise ApiError(ErrorCode.invalid_request, str(exc)) from exc
                    except S3Error as exc:
                        if exc.status_code != 404:
                            raise ApiError(ErrorCode.storage_unavailable, str(exc)) from exc
            c.deleted_at = now
            c.purge_request_id = purge.id
            offload_deleted += 1

        if server_page_ids:
            await session.execute(
                delete(PageBody).where(
                    PageBody.org_id == org_id,
                    PageBody.page_id.in_(server_page_ids),
                )
            )

    cmds: list[DeviceCommand] = []
    if device_pages_by_dev:
        device_rows = {
            d.id: d
            for d in await session.scalars(
                owned(Device, org_id).where(Device.id.in_(list(device_pages_by_dev.keys())))
            )
        }
        for device_id, dev_pages in device_pages_by_dev.items():
            dev = device_rows.get(device_id)
            if dev is None or dev.revoked_at is not None:
                continue
            payload = PurgePagesPayload(
                purge_request_id=purge.id,
                client_uids=[p.client_uid for p in dev_pages],
            ).model_dump(mode="json")
            cmds.append(
                commands.create(
                    session,
                    org_id,
                    device_id,
                    CommandType.purge_pages.value,
                    payload,
                    user_id=user_id,
                )
            )

    if not cmds:
        purge.deleted_count = offload_deleted
        purge.status = PurgeStatus.completed.value
        purge.completed_at = now
    else:
        purge.deleted_count = offload_deleted

    return purge, cmds


async def ack_purge(
    session: AsyncSession,
    *,
    org_id: UUID,
    device_id: UUID,
    purge_request_id: UUID,
    deleted_uids: list[str],
    missing_uids: list[str],
) -> PurgeRequest:
    purge = await get_owned(session, PurgeRequest, org_id, purge_request_id)
    if purge is None:
        raise not_found()

    all_uids = list({*deleted_uids, *missing_uids})
    now = utcnow()
    newly_deleted = 0
    if all_uids:
        pages = list(
            await session.scalars(
                owned(Page, org_id).where(
                    Page.device_id == device_id,
                    Page.client_uid.in_(all_uids),
                )
            )
        )
        page_ids = [p.id for p in pages]
        if page_ids:
            copies = list(
                await session.scalars(
                    owned(PageCopy, org_id).where(
                        PageCopy.page_id.in_(page_ids),
                        PageCopy.location == "device",
                        PageCopy.deleted_at.is_(None),
                    )
                )
            )
            for c in copies:
                c.deleted_at = now
                c.purge_request_id = purge.id
                newly_deleted += 1

    purge.deleted_count += newly_deleted

    # Mark matching purge_pages command(s) acked and complete when all finish.
    pending_cmds = list(
        await session.scalars(
            owned(DeviceCommand, org_id).where(
                DeviceCommand.type == CommandType.purge_pages.value,
                DeviceCommand.status.in_(("pending", "delivered")),
            )
        )
    )
    still_open = False
    for cmd in pending_cmds:
        if cmd.payload.get("purge_request_id") != str(purge.id):
            continue
        if cmd.device_id == device_id:
            cmd.status = "acked"
            cmd.acked_at = now
        else:
            still_open = True

    if not still_open and purge.status == PurgeStatus.pending.value:
        purge.status = PurgeStatus.completed.value
        purge.completed_at = now
    return purge


async def mark_local_purged(
    session: AsyncSession,
    *,
    org_id: UUID,
    device_id: UUID,
    client_uids: list[str],
) -> int:
    if not client_uids:
        return 0
    pages = list(
        await session.scalars(
            owned(Page, org_id).where(
                Page.device_id == device_id,
                Page.client_uid.in_(client_uids),
            )
        )
    )
    if not pages:
        return 0
    copies = list(
        await session.scalars(
            owned(PageCopy, org_id).where(
                PageCopy.page_id.in_([p.id for p in pages]),
                PageCopy.location == "device",
                PageCopy.deleted_at.is_(None),
            )
        )
    )
    now = utcnow()
    for c in copies:
        c.deleted_at = now
    return len(copies)
