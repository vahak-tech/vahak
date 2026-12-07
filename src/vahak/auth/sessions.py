"""Server-side admin sessions behind a __Host- cookie."""

import secrets
from datetime import timedelta

from sqlalchemy import select

from vahak.auth.keys import sha256_hex
from vahak.ids import utcnow
from vahak.models import AdminSession, User

COOKIE = "__Host-vahak_session"
PLAIN_COOKIE = "vahak_session"
IDLE = timedelta(hours=8)
ABSOLUTE = timedelta(days=7)
TOUCH_EVERY = timedelta(minutes=1)


def cookie_settings(config) -> tuple[str, bool]:
    if config.allow_insecure_cookies:
        return PLAIN_COOKIE, False
    return COOKIE, True


def create(session, user: User, ip: str, user_agent: str) -> str:
    token = secrets.token_urlsafe(32)
    now = utcnow()
    session.add(
        AdminSession(
            org_id=user.org_id,
            user_id=user.id,
            token_hash=sha256_hex(token),
            created_at=now,
            last_seen_at=now,
            expires_at=now + ABSOLUTE,
            ip=ip,
            user_agent=user_agent[:300],
        )
    )
    return token


async def resolve(db, token: str, *, touch: bool = True) -> tuple[User, AdminSession] | None:
    now = utcnow()
    async with db.read() as session:
        row = await session.scalar(
            select(AdminSession).where(AdminSession.token_hash == sha256_hex(token))
        )
        if row is None or row.revoked_at or row.expires_at <= now:
            return None
        if row.last_seen_at <= now - IDLE:
            return None
        user = await session.scalar(
            select(User).where(User.id == row.user_id, User.org_id == row.org_id)
        )
        if user is None or user.disabled_at:
            return None
    if touch and row.last_seen_at <= now - TOUCH_EVERY:
        async with db.write() as session:
            live = await session.get(AdminSession, row.id)
            if live:
                live.last_seen_at = now
    return user, row
