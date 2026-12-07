"""Who is calling. Sessions work only on /api, device tokens only on /v1."""

import hmac
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import Request
from sqlalchemy import select

from vahak.api.errors import ApiError, too_many
from vahak.api.netutil import client_ip, egress_key
from vahak.auth import sessions
from vahak.auth.keys import sha256_hex
from vahak.ids import utcnow
from vahak.models import AdminSession, Device, DeviceToken, User
from vahak.services import settings
from vahak.state import AppState
from vahak_protocol.errors import ErrorCode
from vahak_protocol.version import PROTOCOL_HEADER, PROTOCOL_VERSION, is_compatible

SUPPORTED_MIN = SUPPORTED_MAX = PROTOCOL_VERSION
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
CSRF_HEADER = "X-CSRF-Token"


def app_state(request: Request) -> AppState:
    return request.app.state.vahak


async def observed_ip(request: Request) -> str:
    async with app_state(request).db.read() as session:
        proxies = await settings.get(session, settings.TRUSTED_PROXIES)
    return client_ip(request, proxies or [])


def check_origin(request: Request) -> None:
    """A browser sends Origin on every state-changing request. Anything else is refused."""
    origin = request.headers.get("origin", "")
    public = app_state(request).config.public_url
    parts = urlsplit(origin)
    if public:
        wanted = urlsplit(public)
        good = (parts.scheme, parts.netloc) == (wanted.scheme, wanted.netloc)
    else:
        good = bool(parts.netloc) and parts.netloc == request.headers.get("host")
    if not good:
        raise ApiError("bad_origin", "The request came from another origin.", status=403)


@dataclass(frozen=True)
class Admin:
    user: User
    session: AdminSession
    token: str

    @property
    def org_id(self) -> UUID:
        # In managed mode the org is the user's. Self-hosted has only one.
        return self.user.org_id


async def signed_in(request: Request) -> Admin:
    state = app_state(request)
    token = request.cookies.get(sessions.COOKIE)
    if not token and state.config.allow_insecure_cookies:
        token = request.cookies.get(sessions.PLAIN_COOKIE)
    found = await sessions.resolve(state.db, token) if token else None
    if not found:
        raise ApiError(ErrorCode.unauthorized, "Sign in first.")
    return Admin(found[0], found[1], token)


def check_csrf(request: Request, admin: Admin) -> None:
    check_origin(request)
    expected = app_state(request).keys.csrf_token(admin.token)
    if not hmac.compare_digest(request.headers.get(CSRF_HEADER, "").encode(), expected.encode()):
        raise ApiError("csrf_failed", "The CSRF token is missing or wrong.", status=403)


async def admin(request: Request) -> Admin:
    """The guard on every admin route: session, then CSRF and role for anything but a read."""
    who = await signed_in(request)
    if request.method not in SAFE_METHODS:
        check_csrf(request, who)
        if who.user.read_only:
            raise ApiError("read_only", "This login can only read.", status=403)
    return who


async def protocol_version(request: Request) -> str:
    value = request.headers.get(PROTOCOL_HEADER, "")
    if not is_compatible(value, SUPPORTED_MIN, SUPPORTED_MAX):
        raise ApiError(
            ErrorCode.protocol_incompatible,
            "This server does not support that protocol version.",
            details={"min": SUPPORTED_MIN, "max": SUPPORTED_MAX},
        )
    return value


@dataclass(frozen=True)
class Caller:
    device: Device
    token_id: UUID
    ip: str

    @property
    def egress(self) -> str:
        return egress_key(self.ip)


async def device(request: Request) -> Caller:
    """The device and its org come from the token, never from a path or body."""
    version = await protocol_version(request)
    state = app_state(request)
    ip = await observed_ip(request)
    bad_key = egress_key(ip)
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise ApiError(ErrorCode.unauthorized, "A device token is required.")
    now = utcnow()
    async with state.db.read() as session:
        # The org is unknown until the token is found, so this lookup is global.
        row = await session.scalar(
            select(DeviceToken).where(DeviceToken.token_hash == sha256_hex(token))
        )
        found = None
        if row is not None:
            found = await session.scalar(
                select(Device).where(Device.org_id == row.org_id, Device.id == row.device_id)
            )
    if row is None or found is None:
        wait = state.limits.bad_token.take(bad_key)
        if wait:
            raise too_many(wait)
        raise ApiError(ErrorCode.unauthorized, "The device token is not known.")
    if found.status == "revoked":
        raise ApiError(ErrorCode.device_revoked, "The admin has revoked this device.")
    if row.revoked_at or (row.expires_at and row.expires_at <= now):
        raise ApiError(ErrorCode.unauthorized, "The device token is no longer valid.")
    wait = state.limits.device_calls.take(str(found.id))
    if wait:
        raise too_many(wait)
    async with state.db.write() as session:
        live = await session.get(Device, found.id)
        if live.status != "paired":
            raise ApiError(ErrorCode.device_revoked, "The admin has revoked this device.")
        live.last_seen_at = now
        live.egress_ip, live.egress_ip_seen_at = ip, now
        live.protocol_version = version
        (await session.get(DeviceToken, row.id)).last_used_at = now
    return Caller(live, row.id, ip)


__all__ = [
    "Admin",
    "Caller",
    "User",
    "admin",
    "app_state",
    "check_csrf",
    "check_origin",
    "device",
    "observed_ip",
    "protocol_version",
    "signed_in",
]
