"""Storage target management, S3/server page offloading, and push scheduling."""

from __future__ import annotations

import gzip
import hashlib
from collections import defaultdict
from datetime import timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vahak import config
from vahak.api.errors import ApiError, not_found
from vahak.ids import new_id, utcnow
from vahak.models import Device, DeviceCommand, Job, Page, PageBody, PageCopy, RelayRequest, Source, StorageTarget
from vahak.services import commands, s3, settings
from vahak.services.access import get_owned, owned
from vahak.services.s3 import EndpointBlockedError, S3Credentials, S3Error
from vahak.state import AppState
from vahak_protocol.common import CommandType
from vahak_protocol.errors import ErrorCode
from vahak_protocol.relay import PushPageItem, PushPagesPayload

PUSH_TTL = timedelta(minutes=10)


def mask_access_key(access_key_id: str) -> str:
    clean = access_key_id.strip()
    if len(clean) <= 8:
        return "***"
    return f"{clean[:4]}...{clean[-4:]}"


def target_to_creds(target: StorageTarget, state: AppState) -> S3Credentials:
    return S3Credentials(
        endpoint_url=target.endpoint_url or "",
        region=target.region,
        bucket=target.bucket,
        access_key_id=target.access_key_id,
        secret_access_key=state.keys.decrypt_secret(target.secret_ciphertext),
        prefix=target.prefix or "",
    )


async def _allow_private_storage(session: AsyncSession) -> bool:
    return bool(await settings.get(session, settings.ALLOW_PRIVATE_STORAGE))


def _validate_url(endpoint_url: str, *, allow_private: bool, state: AppState) -> str:
    try:
        return s3.validate_endpoint_url(
            endpoint_url,
            allow_private=allow_private,
            resolve_dns=(state.s3_transport is None),
        )
    except EndpointBlockedError as exc:
        raise ApiError(ErrorCode.invalid_request, str(exc)) from exc


async def create_target(
    session: AsyncSession,
    state: AppState,
    *,
    org_id: UUID,
    name: str,
    endpoint_url: str,
    region: str,
    bucket: str,
    access_key_id: str,
    secret_access_key: str,
    prefix: str = "",
) -> StorageTarget:
    allow_private = await _allow_private_storage(session)
    clean_url = _validate_url(endpoint_url, allow_private=allow_private, state=state)
    clean_name = name.strip()
    clean_region = region.strip()
    clean_bucket = bucket.strip()
    clean_ak = access_key_id.strip()
    if not clean_name or not clean_region or not clean_bucket or not clean_ak or not secret_access_key:
        raise ApiError(ErrorCode.invalid_request, "Storage target fields cannot be empty.")

    row = StorageTarget(
        org_id=org_id,
        name=clean_name,
        kind="s3",
        endpoint_url=clean_url,
        region=clean_region,
        bucket=clean_bucket,
        prefix=prefix.strip("/"),
        access_key_id=clean_ak,
        secret_ciphertext=state.keys.encrypt_secret(secret_access_key),
        access_key_preview=mask_access_key(clean_ak),
        created_at=utcnow(),
    )
    session.add(row)
    return row


async def update_target(
    session: AsyncSession,
    state: AppState,
    target: StorageTarget,
    *,
    name: str | None = None,
    endpoint_url: str | None = None,
    region: str | None = None,
    bucket: str | None = None,
    prefix: str | None = None,
    access_key_id: str | None = None,
    secret_access_key: str | None = None,
) -> StorageTarget:
    if endpoint_url is not None:
        allow_private = await _allow_private_storage(session)
        target.endpoint_url = _validate_url(endpoint_url, allow_private=allow_private, state=state)
    if name is not None:
        clean = name.strip()
        if not clean:
            raise ApiError(ErrorCode.invalid_request, "Name cannot be empty.")
        target.name = clean
    if region is not None:
        clean = region.strip()
        if not clean:
            raise ApiError(ErrorCode.invalid_request, "Region cannot be empty.")
        target.region = clean
    if bucket is not None:
        clean = bucket.strip()
        if not clean:
            raise ApiError(ErrorCode.invalid_request, "Bucket cannot be empty.")
        target.bucket = clean
    if prefix is not None:
        target.prefix = prefix.strip("/")
    if access_key_id is not None:
        clean = access_key_id.strip()
        if not clean:
            raise ApiError(ErrorCode.invalid_request, "Access key ID cannot be empty.")
        target.access_key_id = clean
        target.access_key_preview = mask_access_key(clean)
    if secret_access_key is not None and secret_access_key != "":
        target.secret_ciphertext = state.keys.encrypt_secret(secret_access_key)
    return target


async def verify_target(session: AsyncSession, state: AppState, target: StorageTarget) -> None:
    allow_private = await _allow_private_storage(session)
    creds = target_to_creds(target, state)
    try:
        await s3.head_bucket(creds, allow_private=allow_private, transport=state.s3_transport)
    except EndpointBlockedError as exc:
        raise ApiError(ErrorCode.invalid_request, str(exc)) from exc
    except S3Error as exc:
        raise ApiError(ErrorCode.storage_unavailable, str(exc)) from exc


async def get_active_target(
    session: AsyncSession, org_id: UUID, target_id: UUID
) -> StorageTarget:
    row = await get_owned(session, StorageTarget, org_id, target_id)
    if row is None or row.archived_at is not None:
        raise not_found()
    return row


def verify_page_digest(page: Page, raw_bytes: bytes) -> str:
    digest = hashlib.sha256(raw_bytes).hexdigest()
    expected = page.content_hash
    if expected:
        expected_hex = expected.split(":", 1)[1] if ":" in expected else expected
        if expected_hex != digest:
            raise ApiError(
                ErrorCode.invalid_request,
                "Uploaded page content does not match expected content_hash.",
            )
    return digest


async def offload_page_bytes(
    session: AsyncSession,
    state: AppState,
    page: Page,
    raw_bytes: bytes,
    *,
    require_destination: bool = True,
) -> list[str]:
    """Store page content in S3 and/or local server PageBody per the page's Source config."""
    digest = verify_page_digest(page, raw_bytes)
    job = await session.get(Job, page.job_id)
    if job is None or job.org_id != page.org_id:
        raise not_found()
    source = await session.get(Source, job.source_id)
    if source is None or source.org_id != page.org_id:
        raise not_found()

    existing = list(
        await session.scalars(
            owned(PageCopy, page.org_id).where(
                PageCopy.page_id == page.id,
                PageCopy.deleted_at.is_(None),
            )
        )
    )
    existing_by_loc = {c.location: c for c in existing}

    stored_locations: list[str] = []
    now = utcnow()
    allow_private = await _allow_private_storage(session)

    if source.storage_target_id is not None:
        target = await session.get(StorageTarget, source.storage_target_id)
        if target is not None and target.org_id == page.org_id and target.archived_at is None:
            s3_copy = existing_by_loc.get("s3")
            if s3_copy is None or s3_copy.status != "stored":
                object_key = s3.build_object_key(
                    target.prefix,
                    "sources",
                    str(source.id),
                    "jobs",
                    str(job.id),
                    f"{page.id}",
                )
                creds = target_to_creds(target, state)
                try:
                    await s3.put_object(
                        creds,
                        object_key,
                        raw_bytes,
                        content_type="text/html; charset=utf-8",
                        allow_private=allow_private,
                        transport=state.s3_transport,
                    )
                except EndpointBlockedError as exc:
                    raise ApiError(ErrorCode.invalid_request, str(exc)) from exc
                except S3Error as exc:
                    raise ApiError(ErrorCode.storage_unavailable, str(exc)) from exc

                if s3_copy is None:
                    session.add(
                        PageCopy(
                            org_id=page.org_id,
                            page_id=page.id,
                            location="s3",
                            status="stored",
                            storage_target_id=target.id,
                            object_key=object_key,
                            size_bytes=len(raw_bytes),
                            stored_at=now,
                        )
                    )
                else:
                    s3_copy.status = "stored"
                    s3_copy.storage_target_id = target.id
                    s3_copy.object_key = object_key
                    s3_copy.size_bytes = len(raw_bytes)
                    s3_copy.stored_at = now
            stored_locations.append("s3")

    if source.store_on_server and state.config.mode == config.SELF_HOSTED:
        body = await session.scalar(
            select(PageBody).where(PageBody.org_id == page.org_id, PageBody.page_id == page.id)
        )
        if body is None:
            session.add(
                PageBody(
                    org_id=page.org_id,
                    page_id=page.id,
                    content_gzip=gzip.compress(raw_bytes),
                    size_bytes=len(raw_bytes),
                    sha256=digest,
                    created_at=now,
                )
            )
        srv_copy = existing_by_loc.get("server")
        if srv_copy is None:
            session.add(
                PageCopy(
                    org_id=page.org_id,
                    page_id=page.id,
                    location="server",
                    status="stored",
                    size_bytes=len(raw_bytes),
                    stored_at=now,
                )
            )
        elif srv_copy.status != "stored":
            srv_copy.status = "stored"
            srv_copy.size_bytes = len(raw_bytes)
            srv_copy.stored_at = now
        stored_locations.append("server")

    if require_destination and not stored_locations:
        raise ApiError(
            ErrorCode.conflict,
            "Source has no offload destination configured (S3 target or store_on_server).",
        )
    return stored_locations


async def load_offloaded_bytes(
    session: AsyncSession, state: AppState, page: Page
) -> bytes | None:
    """Return decompressed bytes from server PageBody or S3 if an offloaded copy exists."""
    copies = list(
        await session.scalars(
            owned(PageCopy, page.org_id).where(
                PageCopy.page_id == page.id,
                PageCopy.deleted_at.is_(None),
                PageCopy.status == "stored",
            )
        )
    )
    by_loc = {c.location: c for c in copies}

    if "server" in by_loc:
        body = await session.scalar(
            select(PageBody).where(PageBody.org_id == page.org_id, PageBody.page_id == page.id)
        )
        if body is not None:
            return gzip.decompress(body.content_gzip)

    s3_copy = by_loc.get("s3")
    if s3_copy is not None and s3_copy.storage_target_id and s3_copy.object_key:
        target = await session.get(StorageTarget, s3_copy.storage_target_id)
        if target is not None and target.org_id == page.org_id:
            allow_private = await _allow_private_storage(session)
            try:
                return await s3.get_object(
                    target_to_creds(target, state),
                    s3_copy.object_key,
                    allow_private=allow_private,
                    transport=state.s3_transport,
                )
            except EndpointBlockedError as exc:
                raise ApiError(ErrorCode.invalid_request, str(exc)) from exc
            except S3Error as exc:
                raise ApiError(ErrorCode.storage_unavailable, str(exc)) from exc

    return None


async def queue_push_for_pages(
    session: AsyncSession,
    *,
    org_id: UUID,
    pages: list[Page],
    delete_after: bool = False,
    user_id: UUID | None = None,
    only_missing_destination: Source | None = None,
    mode: str = config.SELF_HOSTED,
) -> list[DeviceCommand]:
    """Queue push_pages commands grouped by device for pages still living on devices."""
    if not pages:
        return []
    page_ids = [p.id for p in pages]
    copies = list(
        await session.scalars(
            owned(PageCopy, org_id).where(
                PageCopy.page_id.in_(page_ids),
                PageCopy.deleted_at.is_(None),
                PageCopy.status == "stored",
            )
        )
    )
    locs_by_page: dict[UUID, set[str]] = defaultdict(set)
    for c in copies:
        locs_by_page[c.page_id].add(c.location)

    need_s3 = bool(only_missing_destination and only_missing_destination.storage_target_id)
    need_srv = bool(
        only_missing_destination
        and only_missing_destination.store_on_server
        and mode == config.SELF_HOSTED
    )

    by_device: dict[UUID, list[Page]] = defaultdict(list)
    for p in pages:
        locs = locs_by_page.get(p.id, set())
        if "device" not in locs or not p.client_uid:
            continue
        if only_missing_destination is not None:
            has_s3 = (not need_s3) or ("s3" in locs)
            has_srv = (not need_srv) or ("server" in locs)
            if has_s3 and has_srv:
                continue
        by_device[p.device_id].append(p)

    if not by_device:
        return []

    now = utcnow()
    rows: list[DeviceCommand] = []
    # Only queue commands for non-revoked devices.
    device_rows = {
        d.id: d
        for d in await session.scalars(
            owned(Device, org_id).where(Device.id.in_(list(by_device.keys())))
        )
    }
    for device_id, dev_pages in by_device.items():
        dev = device_rows.get(device_id)
        if dev is None or dev.revoked_at is not None:
            continue
        req = RelayRequest(
            id=new_id(),
            org_id=org_id,
            device_id=device_id,
            page_id=dev_pages[0].id,
            kind="push",
            status="pending",
            created_by_user_id=user_id,
            expires_at=now + PUSH_TTL,
            created_at=now,
        )
        session.add(req)
        payload = PushPagesPayload(
            request_id=req.id,
            pages=[PushPageItem(page_id=p.id, client_uid=p.client_uid) for p in dev_pages],
            delete_after=delete_after,
        ).model_dump(mode="json")
        rows.append(
            commands.create(
                session,
                org_id,
                device_id,
                CommandType.push_pages.value,
                payload,
                user_id=user_id,
            )
        )
    return rows
