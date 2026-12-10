"""Outbound alerts and signed webhook deliveries (Pro feature)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import smtplib
from datetime import datetime
from email.message import EmailMessage
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from vahak.api.errors import ApiError
from vahak.commercial.store import current_entitlements
from vahak.ids import new_id, utcnow
from vahak.models import AlertChannel, AlertDelivery, Source
from vahak.models.alerts import ALERT_EVENTS, ALERT_KINDS
from vahak.services import s3, settings
from vahak.services.access import get_owned, owned
from vahak.services.s3 import EndpointBlockedError
from vahak.state import AppState
from vahak_protocol.errors import ErrorCode

log = logging.getLogger("vahak.alerts")
TIMEOUT_S = 10.0


def validate_webhook_url(url: str, *, allow_private: bool, state: AppState) -> str:
    try:
        return s3.validate_endpoint_url(
            url,
            allow_private=allow_private,
            resolve_dns=(state.alert_transport is None),
        )
    except EndpointBlockedError as exc:
        raise ApiError(ErrorCode.invalid_request, str(exc)) from exc


def validate_events(events: list[str]) -> list[str]:
    clean = list(dict.fromkeys(e.strip() for e in events if e.strip()))
    if not clean:
        raise ApiError(ErrorCode.invalid_request, "Select at least one alert event.")
    bad = [e for e in clean if e not in ALERT_EVENTS]
    if bad:
        raise ApiError(ErrorCode.invalid_request, f"Unsupported alert event(s): {', '.join(bad)}")
    return clean


def sign_payload(secret: str, raw: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _format_summary(event_type: str, data: dict[str, Any]) -> str:
    if event_type == "content_changed":
        prev = str(data.get("previous_hash", ""))[:16]
        curr = str(data.get("content_hash", ""))[:16]
        tag = f" [{data['required_tag']}]" if data.get("required_tag") else ""
        delta = f" — {data['delta_summary']}" if data.get("delta_summary") else ""
        url = data.get("url", "page")
        return f"[Vahak] Content changed on {url}{tag} ({prev} -> {curr}){delta}"
    if event_type == "job_completed":
        return (
            f"[Vahak] Job {str(data.get('job_id', ''))[:8]} completed "
            f"({data.get('total_pages', 0)} pages)"
        )
    if event_type == "job_failed":
        return (
            f"[Vahak] Job {str(data.get('job_id', ''))[:8]} finished as "
            f"{data.get('status', 'failed')} ({data.get('total_failed_urls', 0)} failed)"
        )
    if event_type == "host_blocked":
        return f"[Vahak] Host blocked: {data.get('host', '?')} from {data.get('egress_ip', '?')}"
    if event_type == "device_offline":
        return f"[Vahak] Device offline: {data.get('device_name', '?')}"
    if event_type == "schedule_failed":
        return (
            f"[Vahak] Schedule '{data.get('schedule_name', '?')}' failed "
            f"({data.get('consecutive_failures', 1)} consecutive failure(s)): "
            f"{data.get('error', 'error')}"
        )
    if event_type == "schedule_paused":
        return (
            f"[Vahak] Schedule '{data.get('schedule_name', '?')}' auto-paused: "
            f"{data.get('reason', 'paused')}"
        )
    if event_type == "schedule_skipped":
        return (
            f"[Vahak] Schedule '{data.get('schedule_name', '?')}' skipped: "
            f"{data.get('reason', 'skipped')}"
        )
    return f"[Vahak] Event {event_type}"


def _send_smtp(cfg: dict[str, Any], password: str | None, subject: str, body_text: str) -> None:
    host = str(cfg.get("smtp_host", "")).strip()
    port = int(cfg.get("smtp_port", 587))
    sender = str(cfg.get("from_email", "")).strip()
    recipients = [str(r).strip() for r in (cfg.get("to_emails") or []) if str(r).strip()]
    use_tls = bool(cfg.get("use_tls", True))
    username = str(cfg.get("smtp_username") or "").strip()
    if not host or not sender or not recipients:
        raise ValueError("Incomplete SMTP configuration (smtp_host, from_email, to_emails).")

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    msg.set_content(body_text)

    with smtplib.SMTP(host, port, timeout=TIMEOUT_S) as smtp:
        if use_tls:
            smtp.starttls()
        if username and password is not None:
            smtp.login(username, password)
        smtp.send_message(msg)


async def send_http_webhook(
    state: AppState,
    url: str,
    body_dict: dict[str, Any],
    *,
    event_type: str,
    delivery_id: UUID,
    secret: str | None = None,
    allow_private: bool = False,
) -> tuple[bool, int | None, str | None]:
    # Re-validate right before sending unless an in-memory mock transport is active.
    if state.alert_transport is None:
        validate_webhook_url(url, allow_private=allow_private, state=state)
    raw = json.dumps(body_dict, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "X-Vahak-Event": event_type,
        "X-Vahak-Delivery": str(delivery_id),
    }
    if secret:
        headers["X-Vahak-Signature-256"] = sign_payload(secret, raw)
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_S, transport=state.alert_transport) as client:
            resp = await client.post(url, content=raw, headers=headers)
    except httpx.HTTPError as exc:
        return False, None, str(exc)[:500]
    if 200 <= resp.status_code < 300:
        return True, resp.status_code, None
    return False, resp.status_code, f"HTTP {resp.status_code}: {resp.text[:300]}"


async def _deliver_one(
    state: AppState,
    *,
    kind: str,
    endpoint_url: str | None,
    secret: str | None,
    cfg: dict[str, Any],
    event_type: str,
    data: dict[str, Any],
    delivery_id: UUID,
    timestamp: datetime,
    allow_private: bool,
) -> tuple[bool, int | None, str | None, dict[str, Any]]:
    envelope = {
        "id": str(delivery_id),
        "event": event_type,
        "occurred_at": timestamp.isoformat(),
        "data": data,
    }
    summary = _format_summary(event_type, data)
    if kind == "webhook":
        if not endpoint_url:
            return False, None, "Webhook URL is missing.", envelope
        ok, status_code, err = await send_http_webhook(
            state,
            endpoint_url,
            envelope,
            event_type=event_type,
            delivery_id=delivery_id,
            secret=secret,
            allow_private=allow_private,
        )
        return ok, status_code, err, envelope
    if kind == "slack":
        if not endpoint_url:
            return False, None, "Slack webhook URL is missing.", envelope
        slack_body = {"text": summary}
        ok, status_code, err = await send_http_webhook(
            state,
            endpoint_url,
            slack_body,
            event_type=event_type,
            delivery_id=delivery_id,
            allow_private=allow_private,
        )
        return ok, status_code, err, envelope
    if kind == "discord":
        if not endpoint_url:
            return False, None, "Discord webhook URL is missing.", envelope
        discord_body = {"content": summary}
        ok, status_code, err = await send_http_webhook(
            state,
            endpoint_url,
            discord_body,
            event_type=event_type,
            delivery_id=delivery_id,
            allow_private=allow_private,
        )
        return ok, status_code, err, envelope
    if kind == "email":
        body_text = f"{summary}\n\n{json.dumps(envelope, indent=2, default=str)}"
        try:
            await asyncio.to_thread(_send_smtp, cfg, secret, summary, body_text)
        except Exception as exc:
            return False, None, str(exc)[:500], envelope
        return True, None, None, envelope
    return False, None, f"Unsupported channel kind: {kind}", envelope


async def create_channel(
    session: AsyncSession,
    state: AppState,
    *,
    org_id: UUID,
    user_id: UUID | None,
    name: str,
    kind: str,
    events: list[str],
    source_id: UUID | None = None,
    endpoint_url: str | None = None,
    secret: str | None = None,
    config: dict[str, Any] | None = None,
    enabled: bool = True,
) -> AlertChannel:
    if kind not in ALERT_KINDS:
        raise ApiError(ErrorCode.invalid_request, f"Unsupported alert kind: {kind}")
    clean_name = name.strip()
    if not clean_name:
        raise ApiError(ErrorCode.invalid_request, "Alert channel name cannot be empty.")
    clean_events = validate_events(events)
    if source_id is not None:
        await get_owned(session, Source, org_id, source_id)
    allow_private = bool(await settings.get(session, settings.ALLOW_PRIVATE_STORAGE))
    clean_url: str | None = None
    if kind in ("webhook", "slack", "discord"):
        if not endpoint_url:
            raise ApiError(ErrorCode.invalid_request, f"{kind} alert requires an endpoint_url.")
        clean_url = validate_webhook_url(endpoint_url, allow_private=allow_private, state=state)
    elif kind == "email":
        cfg = dict(config or {})
        recipients = [str(r).strip() for r in (cfg.get("to_emails") or []) if str(r).strip()]
        if not cfg.get("smtp_host") or not cfg.get("from_email") or not recipients:
            raise ApiError(
                ErrorCode.invalid_request,
                "Email alerts require smtp_host, from_email, and to_emails in config.",
            )
    row = AlertChannel(
        org_id=org_id,
        name=clean_name,
        kind=kind,
        enabled=enabled,
        events=clean_events,
        source_id=source_id,
        endpoint_url=clean_url,
        secret_ciphertext=state.keys.encrypt_secret(secret) if secret else None,
        config=dict(config or {}),
        created_by_user_id=user_id,
    )
    session.add(row)
    await session.flush()
    return row


async def emit_event(
    state: AppState,
    org_id: UUID,
    event_type: str,
    data: dict[str, Any],
    *,
    source_id: UUID | None = None,
    channel_id: UUID | None = None,
) -> list[AlertDelivery]:
    """Dispatch an alert event to matching enabled channels when Pro+ licensed."""
    targets: list[tuple[UUID, str, str | None, str | None, dict[str, Any]]] = []
    async with state.db.read() as session:
        ent = await current_entitlements(session, state.config)
        if not ent.features.alerts_webhooks:
            return []
        allow_private = bool(await settings.get(session, settings.ALLOW_PRIVATE_STORAGE))
        query = owned(AlertChannel, org_id)
        if channel_id is not None:
            query = query.where(AlertChannel.id == channel_id)
        else:
            query = query.where(AlertChannel.enabled.is_(True))
        rows = list(await session.scalars(query.order_by(AlertChannel.created_at)))
        for row in rows:
            if channel_id is None:
                if event_type not in (row.events or []):
                    continue
                if row.source_id is not None and source_id != row.source_id:
                    continue
            sec = (
                state.keys.decrypt_secret(row.secret_ciphertext) if row.secret_ciphertext else None
            )
            targets.append((row.id, row.kind, row.endpoint_url, sec, dict(row.config or {})))

    if not targets:
        return []

    now = utcnow()
    built: list[AlertDelivery] = []
    for ch_id, kind, url, sec, cfg in targets:
        delivery_id = new_id()
        ok, http_status, err, envelope = await _deliver_one(
            state,
            kind=kind,
            endpoint_url=url,
            secret=sec,
            cfg=cfg,
            event_type=event_type,
            data=data,
            delivery_id=delivery_id,
            timestamp=now,
            allow_private=allow_private,
        )
        built.append(
            AlertDelivery(
                id=delivery_id,
                org_id=org_id,
                channel_id=ch_id,
                event_type=event_type,
                status="sent" if ok else "failed",
                http_status=http_status,
                error=err,
                payload=envelope,
                created_at=now,
            )
        )

    async with state.db.write() as session:
        for delivery in built:
            session.add(delivery)
    return built
