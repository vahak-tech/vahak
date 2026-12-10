"""What the dashboard sees. No view ever includes a hash, a token or a stored code."""

from datetime import timedelta

from vahak.ids import utcnow
from vahak.models import (
    AlertChannel,
    AlertDelivery,
    Attempt,
    Device,
    Event,
    Export,
    Heartbeat,
    Job,
    JobSchedule,
    JobTarget,
    Page,
    PageCopy,
    PairingCode,
    PurgeRequest,
    ScheduleRun,
    Source,
    SourceRateLimit,
    StorageTarget,
)
from vahak.services import jobs, pairing

RISKY_INTERVAL_MS = 1000


def pick(row, *names: str) -> dict:
    return {name: getattr(row, name) for name in names}


def device(
    row: Device, *, online_after: timedelta, connected: bool, paused: bool, current: dict | None
) -> dict:
    # Offline is computed from the last contact, never stored.
    online = (
        row.status == "paired"
        and row.last_seen_at is not None
        and utcnow() - row.last_seen_at <= online_after
    )
    return {
        **pick(
            row,
            "id",
            "name",
            "status",
            "platform",
            "vahan_version",
            "protocol_version",
            "egress_ip",
            "last_seen_at",
            "sandbox_status",
            "pinned_key_fingerprint",
            "tags",
            "purge_mode",
            "assigned_job_id",
            "paired_at",
            "revoked_at",
            "created_at",
        ),
        "online": online,
        "stream_open": connected,
        "paused": paused,
        "current": current,
        "owner": {"name": row.owner_name, "contact": row.owner_contact, "note": row.owner_note},
        "capabilities": row.capabilities or {},
    }


def pairing_code(row: PairingCode, device_name: str) -> dict:
    if row.used_at:
        state = "used"
    elif row.revoked_at:
        state = "revoked"
    elif not pairing.code_is_live(row):
        state = "expired"
    else:
        state = "active"
    return {
        **pick(row, "id", "device_id", "origin", "expires_at", "used_at", "created_at"),
        "device_name": device_name,
        "state": state,
    }


def pairing_request(row: Device) -> dict:
    return {
        "id": row.id,
        "device_name": row.name,
        "platform": row.platform,
        "vahan_version": row.vahan_version,
        "ip": row.egress_ip,
        "requested_at": row.created_at,
        "owner": {"name": row.owner_name, "contact": row.owner_contact, "note": row.owner_note},
    }


def rule_warnings(rules: list[SourceRateLimit]) -> list[dict]:
    """Shown by default and dismissible. Nothing is blocked."""
    warnings = []
    for rule in rules:
        if rule.min_interval_ms < RISKY_INTERVAL_MS:
            warnings.append(
                {
                    "rule_id": rule.id,
                    "kind": "short_interval",
                    "message": f"{rule.name}: less than 1 second between requests "
                    "is likely to get your connection refused.",
                }
            )
        if rule.max_concurrency > 1:
            warnings.append(
                {
                    "rule_id": rule.id,
                    "kind": "concurrency",
                    "message": f"{rule.name}: more than one request at a time from "
                    "one IP is harder on the site.",
                }
            )
    return warnings


def rate_rule(row: SourceRateLimit) -> dict:
    return pick(row, "id", "scope", "name", "min_interval_ms", "max_concurrency")


def source(row: Source, rules: list[SourceRateLimit]) -> dict:
    rules = sorted(rules, key=lambda r: (r.scope, r.name))
    return {
        **pick(
            row,
            "id",
            "name",
            "base_url",
            "instruction",
            "block_policy",
            "store_on_server",
            "storage_target_id",
            "storage_mode",
            "storage_interval",
            "target_tags",
            "fanout_mode",
            "total_runs",
            "last_run_at",
            "last_run_status",
            "created_at",
            "archived_at",
        ),
        "rate_rules": [rate_rule(r) for r in rules],
        "warnings": rule_warnings(rules),
    }


def job(row: Job, source_name: str, counts: dict[str, int]) -> dict:
    # A reopened job keeps its first finished_at in the database, but is not finished.
    ended = row.status in jobs.TERMINAL
    return {
        **pick(
            row,
            "id",
            "source_id",
            "status",
            "start_mode",
            "queued_at",
            "started_at",
            "total_pages",
            "total_failed_urls",
            "last_error",
            "parameters",
            "schedule_id",
            "on_complete_export_format",
            "on_complete_storage_target_id",
            "on_complete_webhook_url",
            "on_complete_changed_only",
            "on_complete_unwrap_json",
            "target_tags",
            "fanout_mode",
            "created_at",
        ),
        "parent_job_id": str(row.parent_job_id) if row.parent_job_id else None,
        "finished_at": row.finished_at if ended else None,
        "has_instruction": row.instruction is not None,
        "source_name": source_name,
        "counts": counts,
    }


def target(row: JobTarget) -> dict:
    return {
        **pick(row, "id", "url", "status", "attempts_made", "origin", "updated_at"),
        "required_tag": row.required_tag or None,
    }


def attempt(row: Attempt, url: str, device_name: str) -> dict:
    return {
        **pick(
            row,
            "id",
            "target_id",
            "device_id",
            "number",
            "retry_of",
            "status",
            "http_status",
            "egress_ip",
            "started_at",
            "scheduled_start_at",
            "finished_at",
            "error",
            "kind",
            "bytes_in",
            "bytes_out",
            "navigations_seen",
            "sandbox_exit_code",
            "sandbox_killed_by_limit",
            "logs",
        ),
        "url": url,
        "device_name": device_name,
    }


def page_copy(row: PageCopy) -> dict:
    return pick(
        row,
        "id",
        "location",
        "status",
        "device_id",
        "storage_target_id",
        "export_id",
        "purge_request_id",
        "object_key",
        "size_bytes",
        "stored_at",
        "downloaded_at",
        "deleted_at",
    )


def page(row: Page, copies: list[PageCopy] | None = None) -> dict:
    copy_list = list(copies or [])
    return {
        **pick(
            row,
            "id",
            "job_id",
            "attempt_id",
            "device_id",
            "client_uid",
            "url",
            "final_url",
            "http_status",
            "error",
            "fetched_at",
            "content_hash",
            "size_bytes",
            "previous_page_id",
            "previous_hash",
            "changed",
        ),
        "required_tag": row.required_tag or None,
        "copies": [page_copy(c) for c in copy_list],
        "locations": sorted(
            {c.location for c in copy_list if c.deleted_at is None and c.status == "stored"}
        ),
    }


def storage_target(row: StorageTarget) -> dict:
    return pick(
        row,
        "id",
        "name",
        "kind",
        "endpoint_url",
        "region",
        "bucket",
        "prefix",
        "access_key_preview",
        "created_at",
        "archived_at",
    )


def export_row(row: Export) -> dict:
    return {
        **pick(
            row,
            "id",
            "job_id",
            "source_id",
            "storage_target_id",
            "format",
            "status",
            "object_key",
            "total_pages",
            "size_bytes",
            "changed_only",
            "unwrap_json",
            "error",
            "completed_at",
            "expires_at",
            "created_at",
        ),
        "stored_locally": bool(row.local_path),
    }


def purge_row(row: PurgeRequest) -> dict:
    return pick(
        row,
        "id",
        "scope",
        "target_id",
        "status",
        "include_offloaded",
        "total_requested",
        "deleted_count",
        "completed_at",
        "created_at",
    )


def event(row: Event) -> dict:
    return pick(
        row, "id", "at", "actor_type", "actor_id", "action", "object_type", "object_id", "detail"
    )


def heartbeat(row: Heartbeat) -> dict:
    return pick(row, "id", "at", "cpu_percent", "ram_percent", "active_job_id")


def schedule(row: JobSchedule, source_name: str = "") -> dict:
    return {
        **pick(
            row,
            "id",
            "source_id",
            "name",
            "enabled",
            "kind",
            "interval_seconds",
            "cron_expr",
            "timezone",
            "jitter_seconds",
            "starts_at",
            "ends_at",
            "max_runs",
            "run_count",
            "quiet_window_start",
            "quiet_window_end",
            "quiet_window_policy",
            "urls",
            "parameters",
            "allow_concurrent",
            "overlap_policy",
            "misfire_policy",
            "misfire_grace_seconds",
            "queued_runs",
            "max_consecutive_failures",
            "consecutive_failures",
            "last_status",
            "last_error",
            "paused_reason",
            "on_complete_export_format",
            "on_complete_storage_target_id",
            "on_complete_webhook_url",
            "on_complete_changed_only",
            "on_complete_unwrap_json",
            "target_tags",
            "fanout_mode",
            "next_slot_at",
            "next_run_at",
            "last_run_at",
            "last_job_id",
            "created_at",
        ),
        "has_webhook_secret": bool(row.on_complete_webhook_secret_ciphertext),
        "source_name": source_name,
    }


def schedule_run(row: ScheduleRun) -> dict:
    return pick(
        row,
        "id",
        "schedule_id",
        "job_id",
        "scheduled_for",
        "triggered_at",
        "finished_at",
        "trigger_kind",
        "outcome",
        "skip_reason",
        "drift_ms",
        "resolved_parameters",
        "error",
        "created_at",
    )


def alert_channel(row: AlertChannel) -> dict:
    return {
        **pick(
            row,
            "id",
            "name",
            "kind",
            "enabled",
            "events",
            "source_id",
            "endpoint_url",
            "config",
            "created_at",
        ),
        "has_secret": bool(row.secret_ciphertext),
    }


def alert_delivery(row: AlertDelivery) -> dict:
    return pick(
        row,
        "id",
        "channel_id",
        "event_type",
        "status",
        "http_status",
        "error",
        "payload",
        "created_at",
    )
