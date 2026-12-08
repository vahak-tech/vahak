"""Export job/source offloaded pages to .zip or .jsonl on S3 or self-hosted disk."""

from __future__ import annotations

import base64
import io
import json
import zipfile
from datetime import timedelta
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vahak.api.errors import ApiError, not_found
from vahak.ids import new_id, utcnow
from vahak.models import Export, Job, Page, PageCopy, Source, StorageTarget
from vahak.services import s3, settings, storage
from vahak.services.access import get_owned, owned
from vahak.services.s3 import EndpointBlockedError, S3Error
from vahak.state import AppState
from vahak_protocol.common import ExportStatus
from vahak_protocol.errors import ErrorCode

EXPORT_TTL = timedelta(days=7)


def _guess_extension(page: Page, content: bytes) -> str:
    stripped = content.lstrip()
    if stripped.startswith((b"{", b"[")):
        return ".json"
    if stripped.lower().startswith((b"<!doctype", b"<html")):
        return ".html"
    return ".bin"


def _build_jsonl(items: list[tuple[Page, bytes]]) -> bytes:
    lines: list[str] = []
    for page, raw in items:
        record: dict = {
            "id": str(page.id),
            "job_id": str(page.job_id),
            "url": page.url,
            "final_url": page.final_url,
            "http_status": page.http_status,
            "fetched_at": page.fetched_at.isoformat(),
            "content_hash": page.content_hash,
            "previous_hash": page.previous_hash,
            "previous_page_id": str(page.previous_page_id) if page.previous_page_id else None,
            "changed": page.changed,
            "size_bytes": len(raw),
        }
        try:
            record["content"] = raw.decode("utf-8")
        except UnicodeDecodeError:
            record["content_base64"] = base64.b64encode(raw).decode("ascii")
        lines.append(json.dumps(record, ensure_ascii=False))
    return ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")


def _build_zip(items: list[tuple[Page, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        manifest_lines: list[str] = []
        for page, raw in items:
            ext = _guess_extension(page, raw)
            rel = f"pages/{page.id}{ext}"
            zf.writestr(rel, raw)
            manifest_lines.append(
                json.dumps(
                    {
                        "id": str(page.id),
                        "job_id": str(page.job_id),
                        "url": page.url,
                        "final_url": page.final_url,
                        "http_status": page.http_status,
                        "fetched_at": page.fetched_at.isoformat(),
                        "content_hash": page.content_hash,
                        "previous_hash": page.previous_hash,
                        "previous_page_id": (
                            str(page.previous_page_id) if page.previous_page_id else None
                        ),
                        "changed": page.changed,
                        "size_bytes": len(raw),
                        "file": rel,
                    },
                    ensure_ascii=False,
                )
            )
        zf.writestr("manifest.jsonl", ("\n".join(manifest_lines) + "\n").encode("utf-8"))
    return buf.getvalue()


async def create_export(
    session: AsyncSession,
    state: AppState,
    *,
    org_id: UUID,
    user_id: UUID | None,
    fmt: str,
    job_id: UUID | None = None,
    source_id: UUID | None = None,
    storage_target_id: UUID | None = None,
) -> Export:
    if fmt not in ("zip", "jsonl"):
        raise ApiError(ErrorCode.invalid_request, "Export format must be 'zip' or 'jsonl'.")
    if bool(job_id) == bool(source_id):
        raise ApiError(ErrorCode.invalid_request, "Specify exactly one of job_id or source_id.")

    source: Source | None = None
    if job_id is not None:
        job = await get_owned(session, Job, org_id, job_id)
        if job is None:
            raise not_found()
        source = await get_owned(session, Source, org_id, job.source_id)
        pages = list(
            await session.scalars(
                owned(Page, org_id).where(Page.job_id == job.id).order_by(Page.fetched_at, Page.id)
            )
        )
    else:
        source = await get_owned(session, Source, org_id, source_id)
        if source is None:
            raise not_found()
        pages = list(
            await session.scalars(
                select(Page)
                .join(Job, Job.id == Page.job_id)
                .where(Page.org_id == org_id, Job.org_id == org_id, Job.source_id == source.id)
                .order_by(Page.fetched_at, Page.id)
            )
        )

    target: StorageTarget | None = None
    resolved_target_id = storage_target_id or (source.storage_target_id if source else None)
    if resolved_target_id is not None:
        target = await storage.get_active_target(session, org_id, resolved_target_id)

    loaded: list[tuple[Page, bytes]] = []
    for page in pages:
        data = await storage.load_offloaded_bytes(session, state, page)
        if data is not None:
            loaded.append((page, data))

    if not loaded:
        raise ApiError(
            ErrorCode.conflict,
            "No offloaded page content is available to export yet. Push pages to storage first.",
        )

    archive_bytes = _build_jsonl(loaded) if fmt == "jsonl" else _build_zip(loaded)
    now = utcnow()
    export_id = new_id()
    exp = Export(
        id=export_id,
        org_id=org_id,
        job_id=job_id,
        source_id=source_id,
        storage_target_id=target.id if target else None,
        format=fmt,
        status=ExportStatus.pending.value,
        total_pages=len(loaded),
        size_bytes=len(archive_bytes),
        created_by_user_id=user_id,
        created_at=now,
        expires_at=now + EXPORT_TTL,
    )
    session.add(exp)

    if target is not None:
        object_key = s3.build_object_key(target.prefix, "exports", f"{export_id}.{fmt}")
        allow_private = bool(await settings.get(session, settings.ALLOW_PRIVATE_STORAGE))
        try:
            await s3.put_object(
                storage.target_to_creds(target, state),
                object_key,
                archive_bytes,
                content_type="application/zip" if fmt == "zip" else "application/x-ndjson",
                allow_private=allow_private,
                transport=state.s3_transport,
            )
        except EndpointBlockedError as exc:
            exp.status = ExportStatus.failed.value
            exp.error = str(exc)
            raise ApiError(ErrorCode.invalid_request, str(exc)) from exc
        except S3Error as exc:
            exp.status = ExportStatus.failed.value
            exp.error = str(exc)
            raise ApiError(ErrorCode.storage_unavailable, str(exc)) from exc
        exp.object_key = object_key
    else:
        exports_dir = state.config.exports_dir.resolve()
        exports_dir.mkdir(parents=True, exist_ok=True)
        out_path = exports_dir / f"{export_id}.{fmt}"
        out_path.write_bytes(archive_bytes)
        exp.local_path = str(out_path)

    exp.status = ExportStatus.ready.value
    exp.completed_at = now

    # Link offloaded copies included in this export.
    exported_page_ids = [p.id for p, _ in loaded]
    offloaded_copies = list(
        await session.scalars(
            owned(PageCopy, org_id).where(
                PageCopy.page_id.in_(exported_page_ids),
                PageCopy.location.in_(("s3", "server")),
                PageCopy.deleted_at.is_(None),
            )
        )
    )
    for c in offloaded_copies:
        c.export_id = exp.id

    return exp


async def read_export_bytes(
    session: AsyncSession, state: AppState, exp: Export
) -> tuple[bytes, str, str]:
    if exp.status != ExportStatus.ready.value:
        raise ApiError(ErrorCode.conflict, "Export is not ready for download.")

    media_type = "application/zip" if exp.format == "zip" else "application/x-ndjson"
    filename = f"export-{exp.id}.{exp.format}"

    if exp.storage_target_id and exp.object_key:
        target = await get_owned(session, StorageTarget, exp.org_id, exp.storage_target_id)
        if target is None:
            raise not_found()
        allow_private = bool(await settings.get(session, settings.ALLOW_PRIVATE_STORAGE))
        try:
            data = await s3.get_object(
                storage.target_to_creds(target, state),
                exp.object_key,
                allow_private=allow_private,
                transport=state.s3_transport,
            )
        except EndpointBlockedError as exc:
            raise ApiError(ErrorCode.invalid_request, str(exc)) from exc
        except S3Error as exc:
            raise ApiError(ErrorCode.storage_unavailable, str(exc)) from exc
        return data, media_type, filename

    if exp.local_path:
        root = state.config.exports_dir.resolve()
        path = Path(exp.local_path).resolve()
        if not path.is_relative_to(root) or not path.exists():
            raise not_found()
        return path.read_bytes(), media_type, filename

    raise not_found()
