"""What the dashboard sees. No view ever includes a hash, a token or a stored code."""

import hashlib
from datetime import timedelta
from uuid import UUID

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
DEMO_REDACTED = "redacted (demo)"
DEMO_CONTACT = "hidden in demo"
DEMO_URL = "https://redacted.invalid/demo"
_IP_DETAIL_KEYS = frozenset({"ip", "egress_ip", "client_ip", "remote_ip", "observed_ip"})
_SENSITIVE_CONFIG_KEYS = frozenset(
    {
        "host",
        "smtp_host",
        "username",
        "user",
        "recipients",
        "to",
        "from",
        "from_email",
        "password",
        "secret",
        "token",
        "webhook_url",
        "url",
    }
)


def mask_ip(value: str | None) -> str | None:
    if not value:
        return value
    digest = hashlib.sha256(value.encode("utf-8")).digest()
    return f"203.0.113.{1 + (digest[0] % 254)}"


def _mask_contact(value: str | None, *, read_only: bool) -> str | None:
    if read_only and value:
        return DEMO_CONTACT
    return value


def _mask_url(value: str | None, *, read_only: bool) -> str | None:
    if read_only and value:
        return DEMO_URL
    return value


def _mask_detail(detail: dict | None, *, read_only: bool) -> dict | None:
    if not read_only or not isinstance(detail, dict):
        return detail
    masked: dict = {}
    for key, val in detail.items():
        lower = str(key).lower()
        if lower in _IP_DETAIL_KEYS and isinstance(val, str) and val:
            masked[key] = mask_ip(val)
        elif (
            lower in {"endpoint_url", "webhook_url", "on_complete_webhook_url"}
            and isinstance(val, str)
            and val
        ):
            masked[key] = DEMO_URL
        elif lower in {"contact", "owner_contact"} and isinstance(val, str) and val:
            masked[key] = DEMO_CONTACT
        elif isinstance(val, dict):
            masked[key] = _mask_detail(val, read_only=True)
        else:
            masked[key] = val
    return masked


def _mask_alert_config(config: dict | None, *, read_only: bool) -> dict | None:
    if not read_only or not isinstance(config, dict):
        return config
    masked: dict = {}
    for key, val in config.items():
        if str(key).lower() in _SENSITIVE_CONFIG_KEYS and val:
            if isinstance(val, list):
                masked[key] = [DEMO_REDACTED]
            else:
                masked[key] = DEMO_REDACTED
        else:
            masked[key] = val
    return masked


def entitlements(ent, *, read_only: bool = False) -> dict:
    data = ent.model_dump(mode="json")
    if read_only and data.get("email"):
        data["email"] = DEMO_CONTACT
    return data


def pick(row, *names: str) -> dict:
    return {name: getattr(row, name) for name in names}


def device(
    row: Device,
    *,
    online_after: timedelta,
    connected: bool,
    paused: bool,
    current: dict | None,
    read_only: bool = False,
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
        "egress_ip": mask_ip(row.egress_ip) if read_only else row.egress_ip,
        "online": online,
        "stream_open": connected,
        "paused": paused,
        "current": current,
        "owner": {
            "name": row.owner_name,
            "contact": _mask_contact(row.owner_contact, read_only=read_only),
            "note": row.owner_note,
        },
        "capabilities": row.capabilities or {},
    }


def pairing_code(row: PairingCode, device_name: str, *, read_only: bool = False) -> dict:
    if row.used_at:
        state = "used"
    elif row.revoked_at:
        state = "revoked"
    elif not pairing.code_is_live(row):
        state = "expired"
    else:
        state = "active"
    return {
        **pick(row, "id", "device_id", "expires_at", "used_at", "created_at"),
        "origin": DEMO_REDACTED if read_only and row.origin else row.origin,
        "device_name": device_name,
        "state": state,
    }


def pairing_request(row: Device, *, read_only: bool = False) -> dict:
    return {
        "id": row.id,
        "device_name": row.name,
        "platform": row.platform,
        "vahan_version": row.vahan_version,
        "ip": mask_ip(row.egress_ip) if read_only else row.egress_ip,
        "requested_at": row.created_at,
        "owner": {
            "name": row.owner_name,
            "contact": _mask_contact(row.owner_contact, read_only=read_only),
            "note": row.owner_note,
        },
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


def job(
    row: Job,
    source_name: str,
    counts: dict[str, int],
    *,
    read_only: bool = False,
    discovered_count: int = 0,
    requests_count: int = 0,
    first_target_url: str | None = None,
    follow_up_job_id: UUID | None = None,
) -> dict:
    # A reopened job keeps its first finished_at in the database, but is not finished.
    ended = row.status in jobs.TERMINAL
    return {
        **pick(
            row,
            "id",
            "source_id",
            "name",
            "auto_follow_up",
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
            "on_complete_changed_only",
            "on_complete_unwrap_json",
            "target_tags",
            "fanout_mode",
            "created_at",
        ),
        "on_complete_webhook_url": _mask_url(row.on_complete_webhook_url, read_only=read_only),
        "bundle_id": str(row.bundle_id) if row.bundle_id else None,
        "parent_job_id": str(row.parent_job_id) if row.parent_job_id else None,
        "follow_up_job_id": str(follow_up_job_id) if follow_up_job_id else None,
        "finished_at": row.finished_at if ended else None,
        "has_instruction": row.instruction is not None,
        "source_name": source_name,
        "counts": counts,
        "discovered_count": discovered_count,
        "requests_count": requests_count,
        "first_target_url": first_target_url,
    }


def target(row: JobTarget) -> dict:
    return {
        **pick(row, "id", "url", "status", "attempts_made", "origin", "updated_at"),
        "required_tag": row.required_tag or None,
    }


def attempt(row: Attempt, url: str, device_name: str, *, read_only: bool = False) -> dict:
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
        "egress_ip": mask_ip(row.egress_ip) if read_only else row.egress_ip,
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


def storage_target(row: StorageTarget, *, read_only: bool = False) -> dict:
    data = pick(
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
    if read_only:
        if data.get("endpoint_url"):
            data["endpoint_url"] = DEMO_URL
        if data.get("access_key_preview"):
            data["access_key_preview"] = DEMO_REDACTED
    return data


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


def event(row: Event, *, read_only: bool = False) -> dict:
    data = pick(
        row, "id", "at", "actor_type", "actor_id", "action", "object_type", "object_id", "detail"
    )
    if read_only:
        data["detail"] = _mask_detail(data.get("detail"), read_only=True)
    return data


def heartbeat(row: Heartbeat) -> dict:
    return pick(row, "id", "at", "cpu_percent", "ram_percent", "active_job_id")


def schedule(row: JobSchedule, source_name: str = "", *, read_only: bool = False) -> dict:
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
        "on_complete_webhook_url": _mask_url(row.on_complete_webhook_url, read_only=read_only),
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


def alert_channel(row: AlertChannel, *, read_only: bool = False) -> dict:
    return {
        **pick(
            row,
            "id",
            "name",
            "kind",
            "enabled",
            "events",
            "source_id",
            "created_at",
        ),
        "endpoint_url": _mask_url(row.endpoint_url, read_only=read_only),
        "config": _mask_alert_config(row.config, read_only=read_only),
        "has_secret": bool(row.secret_ciphertext),
    }


def alert_delivery(row: AlertDelivery, *, read_only: bool = False) -> dict:
    data = pick(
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
    if read_only:
        data["payload"] = _mask_detail(data.get("payload"), read_only=True)
    return data
