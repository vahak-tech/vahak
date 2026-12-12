"""Model Context Protocol (MCP) JSON-RPC 2.0 server over stdio and HTTP (Pro feature)."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import sys
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any
from uuid import UUID

from vahak import __version__
from vahak.api import views
from vahak.api.errors import ApiError
from vahak.commercial import schedules
from vahak.commercial.keys import LicenseError
from vahak.commercial.store import current_entitlements
from vahak.config import Config
from vahak.ids import utcnow
from vahak.models import (
    AlertChannel,
    Bundle,
    Export,
    Job,
    JobSchedule,
    JobTarget,
    Page,
    PageCopy,
    ScheduleRun,
    Source,
    SourceRateLimit,
)
from vahak.services import (
    bundles,
    diff,
    exports,
    jobs,
    settings,
    sinks,
    storage,
    tags,
    trail,
)
from vahak.services.access import get_owned, owned
from vahak.services.urls import check_url
from vahak.state import AppState
from vahak_protocol.common import BlockPolicy, StartMode, StorageMode
from vahak_protocol.errors import ErrorCode

log = logging.getLogger("vahak.mcp")
SUPPORTED_PROTOCOL = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_bundles",
        "description": "List active signed script bundles available to attach to sources.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "list_sources",
        "description": "List active data sources configured on this Vahak server.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "create_source",
        "description": (
            "Create a data source configured with an existing signed bundle (no arbitrary code)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "base_url": {"type": "string"},
                "bundle_id": {"type": "string"},
                "params": {"type": "object"},
                "block_policy": {"type": "string", "enum": ["auto", "pause", "ignore"]},
                "store_on_server": {"type": "boolean"},
                "storage_target_id": {"type": "string"},
                "storage_mode": {
                    "type": "string",
                    "enum": ["reactive", "periodic", "one_time"],
                },
                "storage_interval": {
                    "type": "integer",
                    "minimum": 30,
                    "maximum": 86400,
                },
                "target_tags": {"type": "array", "items": {"type": "string"}},
                "fanout_mode": {"type": "string", "enum": ["any_one", "per_tag"]},
            },
            "required": ["name", "base_url"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_jobs",
        "description": "List recent jobs with optional status or source_id filter.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string"},
                "source_id": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_job",
        "description": (
            "Get detailed status, target counts, targets, and discovered_links for a job."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string"}},
            "required": ["job_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "create_job",
        "description": "Create and optionally start a job (or follow-up job) for a source.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source_id": {"type": "string"},
                "urls": {"type": "array", "items": {"type": "string"}},
                "start": {"type": "boolean"},
                "name": {"type": "string"},
                "parent_job_id": {"type": "string"},
                "parameters": {"type": "object"},
                "target_tags": {"type": "array", "items": {"type": "string"}},
                "fanout_mode": {"type": "string", "enum": ["any_one", "per_tag"]},
                "on_complete_export_format": {
                    "type": "string",
                    "enum": ["zip", "jsonl", "csv"],
                },
                "on_complete_storage_target_id": {"type": "string"},
                "on_complete_webhook_url": {"type": "string"},
                "on_complete_changed_only": {"type": "boolean"},
                "on_complete_unwrap_json": {"type": "boolean"},
            },
            "required": ["source_id", "urls"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_pages",
        "description": "List fetched page metadata with content-hash change detection fields.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "source_id": {"type": "string"},
                "changed_only": {"type": "boolean"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                "offset": {"type": "integer", "minimum": 0},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_page_content",
        "description": "Read stored page content from S3 or self-hosted server storage by page_id.",
        "inputSchema": {
            "type": "object",
            "properties": {"page_id": {"type": "string"}},
            "required": ["page_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_schedules",
        "description": "List recurring cron/interval job schedules.",
        "inputSchema": {
            "type": "object",
            "properties": {"source_id": {"type": "string"}},
            "additionalProperties": False,
        },
    },
    {
        "name": "create_schedule",
        "description": "Create a recurring cron or interval schedule for a source.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source_id": {"type": "string"},
                "name": {"type": "string"},
                "kind": {"type": "string", "enum": ["interval", "cron"]},
                "interval_seconds": {"type": "integer", "minimum": 60},
                "cron_expr": {"type": "string"},
                "timezone": {"type": "string"},
                "jitter_seconds": {"type": "integer", "minimum": 0, "maximum": 3600},
                "overlap_policy": {
                    "type": "string",
                    "enum": ["skip", "allow", "queue", "cancel_previous"],
                },
                "misfire_policy": {
                    "type": "string",
                    "enum": ["skip", "run_once", "catchup"],
                },
                "misfire_grace_seconds": {"type": "integer", "minimum": 1},
                "max_consecutive_failures": {"type": "integer", "minimum": 1},
                "urls": {"type": "array", "items": {"type": "string"}},
                "parameters": {"type": "object"},
                "on_complete_export_format": {
                    "type": "string",
                    "enum": ["zip", "jsonl"],
                },
                "on_complete_webhook_url": {"type": "string"},
            },
            "required": ["source_id", "name", "kind", "urls"],
            "additionalProperties": False,
        },
    },
    {
        "name": "trigger_schedule",
        "description": "Trigger an existing schedule immediately.",
        "inputSchema": {
            "type": "object",
            "properties": {"schedule_id": {"type": "string"}},
            "required": ["schedule_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_schedule_runs",
        "description": "List recent execution and skip history for a schedule.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "schedule_id": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "required": ["schedule_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_alerts",
        "description": "List configured alert and webhook channels.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "create_export",
        "description": "Build a .zip, .jsonl, or .csv export for a completed job or source.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "format": {"type": "string", "enum": ["zip", "jsonl", "csv"]},
                "job_id": {"type": "string"},
                "source_id": {"type": "string"},
                "storage_target_id": {"type": "string"},
                "changed_only": {"type": "boolean"},
                "unwrap_json": {"type": "boolean"},
            },
            "required": ["format"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_page_diff",
        "description": (
            "Compute unified text diff and JSON key delta for a changed page vs its predecessor."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "page_id": {"type": "string"},
                "context": {"type": "integer", "minimum": 0, "maximum": 20},
            },
            "required": ["page_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_pages",
        "description": "Search fetched pages by source, job, URL substring, tag, or changed flag.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source_id": {"type": "string"},
                "job_id": {"type": "string"},
                "url_contains": {"type": "string"},
                "required_tag": {"type": "string"},
                "changed": {"type": "boolean"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "additionalProperties": False,
        },
    },
]

WRITE_TOOLS = {
    "create_source",
    "create_job",
    "create_schedule",
    "trigger_schedule",
    "create_export",
}


def _json_default(val: Any) -> Any:
    if isinstance(val, UUID):
        return str(val)
    if isinstance(val, datetime):
        return val.isoformat()
    raise TypeError(f"Object of type {type(val).__name__} is not JSON serializable")


def _to_json(obj: Any) -> str:
    return json.dumps(obj, indent=2, default=_json_default, ensure_ascii=True)


def _rpc_result(msg_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _rpc_error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _tool_text(payload: Any, *, is_error: bool = False) -> dict[str, Any]:
    text = payload if isinstance(payload, str) else _to_json(payload)
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _decode_page_content(raw: bytes) -> dict[str, Any]:
    """Decode single-file or multi-artifact ZIP page payloads cleanly for MCP clients."""
    unpacked = diff.unpack_page_artifacts(raw)
    if unpacked is None:
        try:
            return {"encoding": "utf-8", "content": raw.decode("utf-8")}
        except UnicodeDecodeError:
            return {
                "encoding": "base64",
                "content": base64.b64encode(raw).decode("ascii"),
            }

    artifacts: dict[str, str] = {}
    text_artifacts: dict[str, str] = {}
    for fname, data in unpacked.items():
        try:
            decoded = data.decode("utf-8")
            artifacts[fname] = decoded
            text_artifacts[fname] = decoded
        except UnicodeDecodeError:
            artifacts[fname] = f"base64:{base64.b64encode(data).decode('ascii')}"

    primary_bytes, primary_name, _names = diff.extract_primary_content(raw)
    try:
        return {
            "encoding": "utf-8",
            "primary_artifact": primary_name,
            "content": primary_bytes.decode("utf-8"),
            "artifacts": artifacts,
        }
    except UnicodeDecodeError:
        for preferred in ("document.md", "story.md", "content.md", "result.json"):
            if preferred in text_artifacts:
                return {
                    "encoding": "utf-8",
                    "primary_artifact": preferred,
                    "content": text_artifacts[preferred],
                    "artifacts": artifacts,
                }
        if text_artifacts:
            first_text = next(iter(sorted(text_artifacts)))
            return {
                "encoding": "utf-8",
                "primary_artifact": first_text,
                "content": text_artifacts[first_text],
                "artifacts": artifacts,
            }
        return {
            "encoding": "base64",
            "primary_artifact": primary_name,
            "content": base64.b64encode(primary_bytes).decode("ascii"),
            "artifacts": artifacts,
        }


def _bundle_summary(row: Bundle) -> dict[str, Any]:
    info = bundles.view(row)
    manifest = info.get("manifest") or {}
    return {
        **info,
        "signer_fingerprint": row.signing_key_fingerprint,
        "params_schema": manifest.get("parameters_schema"),
        "allowed_hosts": manifest.get("allowed_hosts") or [],
        "needs_browser": bool(manifest.get("needs_browser", False)),
        "entrypoint": manifest.get("entrypoint"),
        "limits": manifest.get("limits"),
    }


async def _call_tool(
    state: AppState,
    org_id: UUID,
    user_id: UUID | None,
    name: str,
    args: dict[str, Any],
    *,
    read_only: bool,
    nudge: Callable[[], Awaitable[None]] | None = None,
) -> dict[str, Any]:
    if read_only and name in WRITE_TOOLS:
        return _tool_text(
            "Read-only session cannot invoke mutating tools.", is_error=True
        )

    try:
        if name == "list_bundles":
            async with state.db.read() as session:
                rows = list(
                    await session.scalars(
                        owned(Bundle, org_id).order_by(
                            Bundle.created_at.desc(), Bundle.id
                        )
                    )
                )
            return _tool_text({"bundles": [_bundle_summary(r) for r in rows]})

        if name == "list_sources":
            async with state.db.read() as session:
                sources = list(
                    await session.scalars(
                        owned(Source, org_id)
                        .where(Source.archived_at.is_(None))
                        .order_by(Source.created_at)
                    )
                )
                rules = list(await session.scalars(owned(SourceRateLimit, org_id)))
            by_src: dict[UUID, list[SourceRateLimit]] = {}
            for r in rules:
                by_src.setdefault(r.source_id, []).append(r)
            return _tool_text(
                {"sources": [views.source(s, by_src.get(s.id, [])) for s in sources]}
            )

        if name == "create_source":
            source_name = str(args.get("name") or "").strip()
            if not source_name or len(source_name) > 200:
                raise ApiError(
                    ErrorCode.invalid_request,
                    "Source name must be between 1 and 200 characters.",
                )
            base_url = check_url(str(args["base_url"]))
            block_policy = BlockPolicy(
                str(args.get("block_policy") or BlockPolicy.auto.value)
            )
            store_on_server = bool(args.get("store_on_server", True))
            st_raw = args.get("storage_target_id")
            st_id = UUID(str(st_raw)) if st_raw else None
            st_mode_raw = args.get("storage_mode")
            st_mode = StorageMode(str(st_mode_raw)).value if st_mode_raw else None
            st_interval_raw = args.get("storage_interval")
            st_interval = int(st_interval_raw) if st_interval_raw is not None else None
            if st_interval is not None and not 30 <= st_interval <= 86_400:
                raise ApiError(
                    ErrorCode.invalid_request,
                    "storage_interval must be between 30 and 86400.",
                )
            src_tags = tags.normalize_tags(
                [str(t) for t in args["target_tags"]]
                if args.get("target_tags") is not None
                else []
            )
            fanout = tags.normalize_fanout_mode(args.get("fanout_mode"))
            bundle_raw = args.get("bundle_id")
            bundle_id = UUID(str(bundle_raw)) if bundle_raw else None
            params = args.get("params")
            if params is not None and not isinstance(params, dict):
                raise ApiError(ErrorCode.invalid_request, "params must be an object.")
            if bundle_id is None and params is not None:
                raise ApiError(
                    ErrorCode.conflict, "Choose a bundle before setting its parameters."
                )

            async with state.db.write() as session:
                if st_id is not None:
                    await storage.get_active_target(session, org_id, st_id)
                    effective_mode = st_mode or StorageMode.reactive.value
                else:
                    effective_mode = None
                bundle: Bundle | None = None
                if bundle_id is not None:
                    bundle = await get_owned(session, Bundle, org_id, bundle_id)
                row = Source(
                    org_id=org_id,
                    name=source_name,
                    base_url=base_url,
                    block_policy=block_policy.value,
                    store_on_server=store_on_server,
                    storage_target_id=st_id,
                    storage_mode=effective_mode,
                    storage_interval=st_interval,
                    target_tags=src_tags,
                    fanout_mode=fanout,
                )
                if bundle is not None:
                    bundles.link_source(row, bundle, dict(params or {}))
                session.add(row)
                await session.flush()
                trail.record(
                    session,
                    org_id,
                    "source_created",
                    actor_type="user" if user_id else "system",
                    actor_id=user_id,
                    object_type="source",
                    object_id=row.id,
                    via="mcp",
                )
                view = views.source(row, [])
            state.hub.publish(org_id, "source", row.id)
            return _tool_text(view)

        if name == "list_jobs":
            limit = min(max(int(args.get("limit", 50)), 1), 200)
            async with state.db.read() as session:
                q = owned(Job, org_id)
                if args.get("status"):
                    q = q.where(Job.status == str(args["status"]))
                if args.get("source_id"):
                    q = q.where(Job.source_id == UUID(str(args["source_id"])))
                rows = list(
                    await session.scalars(
                        q.order_by(Job.created_at.desc(), Job.id.desc()).limit(limit)
                    )
                )
                src_names = {
                    s.id: s.name for s in await session.scalars(owned(Source, org_id))
                }
                items = [
                    views.job(
                        r,
                        src_names.get(r.source_id, ""),
                        await jobs.counts(session, org_id, r.id),
                        read_only=read_only,
                    )
                    for r in rows
                ]
            return _tool_text({"jobs": items})

        if name == "get_job":
            job_id = UUID(str(args["job_id"]))
            async with state.db.read() as session:
                row = await get_owned(session, Job, org_id, job_id)
                src = await get_owned(session, Source, org_id, row.source_id)
                counts = await jobs.counts(session, org_id, row.id)
                (
                    discovered_count,
                    requests_count,
                    first_target_url,
                    follow_up_job_id,
                ) = await jobs.job_extras(session, org_id, row.id)
                discovered_links, _ = await jobs.list_discovered_links(
                    session, row, limit=200, offset=0
                )
                targets = list(
                    await session.scalars(
                        owned(JobTarget, org_id)
                        .where(JobTarget.job_id == job_id)
                        .order_by(JobTarget.created_at)
                        .limit(200)
                    )
                )
            return _tool_text(
                {
                    **views.job(
                        row,
                        src.name,
                        counts,
                        read_only=read_only,
                        discovered_count=discovered_count,
                        requests_count=requests_count,
                        first_target_url=first_target_url,
                        follow_up_job_id=follow_up_job_id,
                    ),
                    "targets": [views.target(t) for t in targets],
                    "discovered_links": discovered_links,
                }
            )

        if name == "create_job":
            source_id = UUID(str(args["source_id"]))
            urls = [str(u) for u in args.get("urls", [])]
            start = bool(args.get("start", True))
            job_name = str(args["name"]) if args.get("name") is not None else None
            parent_raw = args.get("parent_job_id")
            parent_job_id = UUID(str(parent_raw)) if parent_raw else None
            params = args.get("parameters")
            target_tags = (
                [str(t) for t in args["target_tags"]]
                if "target_tags" in args and args["target_tags"] is not None
                else None
            )
            fanout_mode = (
                str(args["fanout_mode"])
                if args.get("fanout_mode") is not None
                else None
            )
            fmt = args.get("on_complete_export_format")
            tgt_raw = args.get("on_complete_storage_target_id")
            tgt_id = UUID(str(tgt_raw)) if tgt_raw else None
            webhook = args.get("on_complete_webhook_url")
            changed_only = bool(args.get("on_complete_changed_only", False))
            unwrap_json = bool(args.get("on_complete_unwrap_json", False))
            async with state.db.write() as session:
                if fmt or tgt_id or webhook:
                    clean_wh = await sinks.validate_sink_fields(
                        session,
                        state,
                        org_id,
                        fmt=fmt,
                        storage_target_id=tgt_id,
                        webhook_url=webhook,
                    )
                else:
                    clean_wh = None
                row = await jobs.create(
                    session,
                    org_id,
                    user_id,
                    source_id,
                    urls,
                    start=start,
                    name=job_name,
                    parent_job_id=parent_job_id,
                    start_mode=StartMode.after_endpoints,
                    parameters=params,
                    on_complete_export_format=fmt,
                    on_complete_storage_target_id=tgt_id,
                    on_complete_webhook_url=clean_wh,
                    on_complete_changed_only=changed_only,
                    on_complete_unwrap_json=unwrap_json,
                    target_tags=target_tags,
                    fanout_mode=fanout_mode,
                )
                src = await get_owned(session, Source, org_id, row.source_id)
                trail.record(
                    session,
                    org_id,
                    "job_created",
                    actor_type="user" if user_id else "system",
                    actor_id=user_id,
                    object_type="job",
                    object_id=row.id,
                    via="mcp",
                )
                view = views.job(
                    row, src.name, await jobs.counts(session, org_id, row.id)
                )
            state.hub.publish(org_id, "job", row.id)
            if start and nudge is not None:
                await nudge()
            return _tool_text(view)

        if name == "list_pages":
            limit = min(max(int(args.get("limit", 50)), 1), 200)
            offset = max(int(args.get("offset", 0)), 0)
            async with state.db.read() as session:
                q = owned(Page, org_id)
                if args.get("job_id"):
                    q = q.where(Page.job_id == UUID(str(args["job_id"])))
                if args.get("source_id"):
                    sid = UUID(str(args["source_id"]))
                    q = q.join(
                        Job, (Job.org_id == Page.org_id) & (Job.id == Page.job_id)
                    ).where(Job.source_id == sid)
                if args.get("changed_only"):
                    q = q.where(Page.changed.is_(True))
                rows = list(
                    await session.scalars(
                        q.order_by(Page.fetched_at.desc(), Page.id.desc())
                        .offset(offset)
                        .limit(limit)
                    )
                )
                copies: dict[UUID, list[PageCopy]] = {}
                if rows:
                    for c in await session.scalars(
                        owned(PageCopy, org_id).where(
                            PageCopy.page_id.in_([r.id for r in rows])
                        )
                    ):
                        copies.setdefault(c.page_id, []).append(c)
            return _tool_text(
                {"pages": [views.page(r, copies.get(r.id, [])) for r in rows]}
            )

        if name == "get_page_content":
            page_id = UUID(str(args["page_id"]))
            async with state.db.read() as session:
                page = await get_owned(session, Page, org_id, page_id)
                raw = await storage.load_offloaded_bytes(session, state, page)
            if raw is None:
                return _tool_text(
                    "Page content is not yet offloaded to S3 or server storage.",
                    is_error=True,
                )
            body: dict[str, Any] = {
                "page_id": str(page.id),
                "url": page.url,
                "content_hash": page.content_hash,
                "changed": page.changed,
                "previous_hash": page.previous_hash,
                **_decode_page_content(raw),
            }
            return _tool_text(body)

        if name == "list_schedules":
            async with state.db.read() as session:
                ent = await current_entitlements(session, state.config)
                if not ent.features.scheduled_jobs:
                    return _tool_text(
                        "Scheduled jobs require an active Vahak Pro+ license.",
                        is_error=True,
                    )
                q = owned(JobSchedule, org_id)
                if args.get("source_id"):
                    q = q.where(JobSchedule.source_id == UUID(str(args["source_id"])))
                rows = list(
                    await session.scalars(q.order_by(JobSchedule.created_at.desc()))
                )
                src_names = {
                    s.id: s.name for s in await session.scalars(owned(Source, org_id))
                }
            return _tool_text(
                {
                    "schedules": [
                        views.schedule(
                            r, src_names.get(r.source_id, ""), read_only=read_only
                        )
                        for r in rows
                    ]
                }
            )

        if name == "create_schedule":
            async with state.db.write() as session:
                ent = await current_entitlements(session, state.config)
                if not ent.features.scheduled_jobs:
                    return _tool_text(
                        "Scheduled jobs require an active Vahak Pro+ license.",
                        is_error=True,
                    )
                row = await schedules.create_schedule(
                    session,
                    state,
                    org_id=org_id,
                    user_id=user_id,
                    source_id=UUID(str(args["source_id"])),
                    name=str(args["name"]),
                    kind=str(args["kind"]),
                    urls=[str(u) for u in args.get("urls", [])],
                    interval_seconds=args.get("interval_seconds"),
                    cron_expr=args.get("cron_expr"),
                    timezone_name=str(args.get("timezone") or "UTC"),
                    jitter_seconds=int(args.get("jitter_seconds") or 0),
                    overlap_policy=args.get("overlap_policy"),
                    misfire_policy=str(args.get("misfire_policy") or "run_once"),
                    misfire_grace_seconds=args.get("misfire_grace_seconds"),
                    max_consecutive_failures=args.get("max_consecutive_failures"),
                    parameters=args.get("parameters"),
                    on_complete_export_format=args.get("on_complete_export_format"),
                    on_complete_webhook_url=args.get("on_complete_webhook_url"),
                )
                src = await get_owned(session, Source, org_id, row.source_id)
                view = views.schedule(row, src.name)
            state.wake_scheduler()
            state.hub.publish(org_id, "schedule", row.id)
            return _tool_text(view)

        if name == "trigger_schedule":
            sched_id = UUID(str(args["schedule_id"]))
            async with state.db.write() as session:
                ent = await current_entitlements(session, state.config)
                if not ent.features.scheduled_jobs:
                    return _tool_text(
                        "Scheduled jobs require an active Vahak Pro+ license.",
                        is_error=True,
                    )
                sched = await get_owned(session, JobSchedule, org_id, sched_id)
                job = await schedules.trigger_schedule(
                    session, sched, utcnow(), user_id=user_id, force=True
                )
                assert job is not None
                src = await get_owned(session, Source, org_id, sched.source_id)
                view = views.job(
                    job, src.name, await jobs.counts(session, org_id, job.id)
                )
            state.wake_scheduler()
            state.hub.publish(org_id, "job", job.id)
            if nudge is not None:
                await nudge()
            return _tool_text(view)

        if name == "list_schedule_runs":
            sched_id = UUID(str(args["schedule_id"]))
            limit = min(max(int(args.get("limit", 25)), 1), 100)
            async with state.db.read() as session:
                ent = await current_entitlements(session, state.config)
                if not ent.features.scheduled_jobs:
                    return _tool_text(
                        "Scheduled jobs require an active Vahak Pro+ license.",
                        is_error=True,
                    )
                await get_owned(session, JobSchedule, org_id, sched_id)
                rows = list(
                    await session.scalars(
                        owned(ScheduleRun, org_id)
                        .where(ScheduleRun.schedule_id == sched_id)
                        .order_by(ScheduleRun.created_at.desc(), ScheduleRun.id.desc())
                        .limit(limit)
                    )
                )
            return _tool_text({"runs": [views.schedule_run(r) for r in rows]})

        if name == "list_alerts":
            async with state.db.read() as session:
                rows = list(
                    await session.scalars(
                        owned(AlertChannel, org_id).order_by(AlertChannel.created_at)
                    )
                )
            return _tool_text(
                {"alerts": [views.alert_channel(r, read_only=read_only) for r in rows]}
            )

        if name == "create_export":
            async with state.db.write() as session:
                exp = await exports.create_export(
                    session,
                    state,
                    org_id=org_id,
                    user_id=user_id,
                    fmt=str(args["format"]),
                    job_id=UUID(str(args["job_id"])) if args.get("job_id") else None,
                    source_id=(
                        UUID(str(args["source_id"])) if args.get("source_id") else None
                    ),
                    storage_target_id=(
                        UUID(str(args["storage_target_id"]))
                        if args.get("storage_target_id")
                        else None
                    ),
                    changed_only=bool(args.get("changed_only", False)),
                    unwrap_json=bool(args.get("unwrap_json", False)),
                )
                view = views.export_row(exp)
            state.hub.publish(org_id, "export", exp.id)
            return _tool_text(view)

        if name == "get_page_diff":
            page_id = UUID(str(args["page_id"]))
            context = max(0, min(int(args.get("context", 3)), 20))
            async with state.db.read() as session:
                result = await diff.compute_page_diff(
                    session, state, org_id=org_id, page_id=page_id, context=context
                )
            return _tool_text(result)

        if name == "search_pages":
            limit = max(1, min(int(args.get("limit", 25)), 100))
            async with state.db.read() as session:
                q = owned(Page, org_id)
                if args.get("job_id"):
                    q = q.where(Page.job_id == UUID(str(args["job_id"])))
                if args.get("source_id"):
                    q = q.join(
                        Job, (Job.org_id == Page.org_id) & (Job.id == Page.job_id)
                    ).where(Job.source_id == UUID(str(args["source_id"])))
                if args.get("url_contains"):
                    q = q.where(Page.url.contains(str(args["url_contains"])))
                if args.get("required_tag"):
                    q = q.where(
                        Page.required_tag == str(args["required_tag"]).strip().lower()
                    )
                if "changed" in args and args["changed"] is not None:
                    q = q.where(Page.changed.is_(bool(args["changed"])))
                rows = list(
                    await session.scalars(
                        q.order_by(Page.fetched_at.desc(), Page.id.desc()).limit(limit)
                    )
                )
            return _tool_text({"pages": [views.page(r) for r in rows]})

        return _tool_text(f"Unknown tool: {name}", is_error=True)
    except (ApiError, ValueError, KeyError) as exc:
        msg = exc.message if isinstance(exc, ApiError) else str(exc)
        return _tool_text(msg, is_error=True)


async def handle_message(
    state: AppState,
    org_id: UUID,
    user_id: UUID | None,
    message: dict[str, Any],
    *,
    read_only: bool = False,
    nudge: Callable[[], Awaitable[None]] | None = None,
) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 MCP request or notification."""
    method = message.get("method")
    msg_id = message.get("id")
    params = message.get("params") or {}

    if not method:
        return _rpc_error(msg_id, -32600, "Invalid JSON-RPC request.")

    # Notifications have no id and expect no response.
    if msg_id is None:
        return None

    if method == "initialize":
        return _rpc_result(
            msg_id,
            {
                "protocolVersion": SUPPORTED_PROTOCOL,
                "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": {"name": "vahak-mcp", "version": __version__},
            },
        )
    if method == "ping":
        return _rpc_result(msg_id, {})
    if method == "tools/list":
        return _rpc_result(msg_id, {"tools": TOOLS})
    if method == "tools/call":
        tool_name = params.get("name")
        if not isinstance(tool_name, str):
            return _rpc_error(msg_id, -32602, "Tool name is required.")
        tool_args = params.get("arguments") or {}
        if not isinstance(tool_args, dict):
            return _rpc_error(msg_id, -32602, "Tool arguments must be an object.")
        result = await _call_tool(
            state,
            org_id,
            user_id,
            tool_name,
            tool_args,
            read_only=read_only,
            nudge=nudge,
        )
        return _rpc_result(msg_id, result)
    if method == "resources/list":
        async with state.db.read() as session:
            sources = list(
                await session.scalars(
                    owned(Source, org_id).where(Source.archived_at.is_(None)).limit(50)
                )
            )
            recent_exports = list(
                await session.scalars(
                    owned(Export, org_id).order_by(Export.created_at.desc()).limit(20)
                )
            )
        resources = [
            {
                "uri": f"vahak://sources/{s.id}",
                "name": s.name,
                "description": s.base_url,
                "mimeType": "application/json",
            }
            for s in sources
        ] + [
            {
                "uri": f"vahak://exports/{e.id}",
                "name": f"export-{str(e.id)[:8]}.{e.format}",
                "description": f"{e.total_pages} pages ({e.status})",
                "mimeType": "application/json",
            }
            for e in recent_exports
        ]
        return _rpc_result(msg_id, {"resources": resources})
    if method == "resources/read":
        uri = str(params.get("uri", ""))
        try:
            if uri.startswith("vahak://sources/"):
                sid = UUID(uri.removeprefix("vahak://sources/"))
                async with state.db.read() as session:
                    src = await get_owned(session, Source, org_id, sid)
                    rules = list(
                        await session.scalars(
                            owned(SourceRateLimit, org_id).where(
                                SourceRateLimit.source_id == sid
                            )
                        )
                    )
                text = _to_json(views.source(src, rules))
            elif uri.startswith("vahak://exports/"):
                eid = UUID(uri.removeprefix("vahak://exports/"))
                async with state.db.read() as session:
                    exp = await get_owned(session, Export, org_id, eid)
                text = _to_json(views.export_row(exp))
            else:
                return _rpc_error(msg_id, -32602, f"Unknown resource URI: {uri}")
        except (ApiError, ValueError) as exc:
            return _rpc_error(msg_id, -32602, str(exc))
        return _rpc_result(
            msg_id,
            {"contents": [{"uri": uri, "mimeType": "application/json", "text": text}]},
        )

    return _rpc_error(msg_id, -32601, f"Method not found: {method}")


async def _serve_stdio_async(config: Config, org_id: UUID | None) -> None:
    state = AppState.open(config)
    try:
        async with state.db.read() as session:
            ent = await current_entitlements(session, config)
            if not ent.features.mcp_server:
                raise LicenseError(
                    "MCP server requires an active Vahak Pro, Team, or Enterprise license "
                    f"(current: {ent.edition}, {ent.status})."
                )
            target_org = org_id or UUID(
                await settings.get(session, settings.DEFAULT_ORG_ID)
            )
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                resp = _rpc_error(None, -32700, "Parse error")
            else:
                if not isinstance(msg, dict):
                    resp = _rpc_error(None, -32600, "Invalid Request")
                else:
                    try:
                        resp = await handle_message(state, target_org, None, msg)
                    except Exception as exc:
                        log.exception(
                            "Unhandled MCP error handling %s", msg.get("method")
                        )
                        resp = _rpc_error(
                            msg.get("id"), -32603, f"Internal error: {exc}"
                        )
            if resp is not None:
                sys.stdout.write(
                    json.dumps(resp, default=_json_default, ensure_ascii=True) + "\n"
                )
                sys.stdout.flush()
    finally:
        await state.db.dispose()


def _configure_stdio_utf8() -> None:
    """Ensure stdio JSON-RPC streams use UTF-8 even when the OS defaults to cp1252."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")


def serve_stdio(config: Config, *, org_id: UUID | None = None) -> None:
    _configure_stdio_utf8()
    logging.basicConfig(stream=sys.stderr, level=logging.INFO)
    asyncio.run(_serve_stdio_async(config, org_id))
