"""Sign in, sign out and who am I."""

import asyncio

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from vahak.api import deps, views
from vahak.api.deps import Admin, app_state
from vahak.api.errors import ApiError, too_many
from vahak.api.netutil import egress_key
from vahak.auth import sessions
from vahak.auth.passwords import verify_password
from vahak.commercial import current_entitlements
from vahak.ids import utcnow
from vahak.models import AdminSession, Org, User
from vahak.services import settings, trail
from vahak_protocol.sandbox import key_fingerprint

router = APIRouter(prefix="/api")


class LoginRequest(BaseModel):
    email: str = Field(min_length=1, max_length=320)
    password: str = Field(min_length=1, max_length=200)


async def _me(request: Request, user: User, token: str) -> dict:
    state = app_state(request)
    async with state.db.read() as session:
        org = await session.get(Org, user.org_id)
        public_key = await settings.get(session, settings.PILOT_PUBLIC_KEY)
        entitlements = await current_entitlements(session, state.config)
    return {
        "user": {"email": user.email, "name": user.name, "read_only": user.read_only},
        "org": {"id": org.id, "name": org.name},
        "csrf_token": state.keys.csrf_token(token),
        "pilot_key_fingerprint": key_fingerprint(public_key) if public_key else None,
        "entitlements": views.entitlements(entitlements, read_only=user.read_only),
        "docs_url": state.config.docs_url,
    }


async def _resolve_demo_user(session, config) -> User | None:
    if not config.demo_mode:
        return None
    email = (config.demo_login_email or "").strip().lower()
    if email:
        user = await session.scalar(select(User).where(User.email == email))
        if user and not user.disabled_at and user.read_only:
            return user
        return None
    users = list(
        await session.scalars(
            select(User)
            .where(User.read_only.is_(True), User.disabled_at.is_(None))
            .order_by(User.created_at, User.id)
            .limit(1)
        )
    )
    return users[0] if users else None


@router.get("/auth/mode")
async def auth_mode(request: Request):
    state = app_state(request)
    if not state.config.demo_mode:
        return {"demo_enabled": False}
    async with state.db.read() as session:
        user = await _resolve_demo_user(session, state.config)
    return {"demo_enabled": user is not None}


@router.post("/auth/demo-login")
async def demo_login(request: Request, response: Response):
    deps.check_origin(request)
    state = app_state(request)
    ip = await deps.observed_ip(request)
    ip_key = egress_key(ip)
    wait = state.limits.login_ip.retry_after(ip_key)
    if wait:
        raise too_many(wait)
    state.limits.login_ip.add(ip_key)
    if not state.config.demo_mode:
        raise ApiError("demo_disabled", "Demo login is not enabled on this server.", status=403)
    async with state.db.read() as session:
        user = await _resolve_demo_user(session, state.config)
    if not user:
        raise ApiError("demo_disabled", "Demo login is not available on this server.", status=403)
    async with state.db.write() as session:
        token = sessions.create(session, user, ip, request.headers.get("user-agent", ""))
        trail.record(
            session,
            user.org_id,
            "login",
            actor_type="user",
            actor_id=user.id,
            ip=ip,
            demo=True,
        )
    cookie_name, secure = sessions.cookie_settings(state.config)
    response.set_cookie(
        cookie_name,
        token,
        max_age=int(sessions.ABSOLUTE.total_seconds()),
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )
    return await _me(request, user, token)


@router.post("/auth/login")
async def login(body: LoginRequest, request: Request, response: Response):
    deps.check_origin(request)
    state = app_state(request)
    ip = await deps.observed_ip(request)
    email = body.email.strip().lower()
    account_key, ip_key = email, egress_key(ip)
    wait = max(
        state.limits.login_account.retry_after(account_key),
        state.limits.login_ip.retry_after(ip_key),
    )
    if wait:
        raise too_many(wait)
    # Counted before the slow password check, so parallel guesses cannot all get past
    # the test above. A sign-in that succeeds takes its count back.
    state.limits.login_account.add(account_key)
    state.limits.login_ip.add(ip_key)
    async with state.db.read() as session:
        user = await session.scalar(select(User).where(User.email == email))
    # An unknown or disabled account costs the same time and gets the same answer.
    usable = user if user and not user.disabled_at else None
    stored = usable.password_hash if usable else None
    if not await asyncio.to_thread(verify_password, stored, body.password):
        if user:
            async with state.db.write() as session:
                trail.record(
                    session,
                    user.org_id,
                    "login_failed",
                    object_type="user",
                    object_id=user.id,
                    ip=ip,
                )
        raise ApiError("invalid_credentials", "The email or password is wrong.", status=401)
    state.limits.login_account.reset(account_key)
    state.limits.login_ip.refund(ip_key)
    async with state.db.write() as session:
        token = sessions.create(session, usable, ip, request.headers.get("user-agent", ""))
        trail.record(session, usable.org_id, "login", actor_type="user", actor_id=usable.id, ip=ip)
    cookie_name, secure = sessions.cookie_settings(state.config)
    response.set_cookie(
        cookie_name,
        token,
        max_age=int(sessions.ABSOLUTE.total_seconds()),
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )
    return await _me(request, usable, token)


@router.post("/auth/logout", status_code=204)
async def logout(request: Request, who: Admin = Depends(deps.signed_in)):
    # Not behind `admin`: the read-only login must be able to sign out.
    deps.check_csrf(request, who)
    async with app_state(request).db.write() as session:
        row = await session.get(AdminSession, who.session.id)
        row.revoked_at = utcnow()
    cookie_name, secure = sessions.cookie_settings(app_state(request).config)
    response = Response(status_code=204)
    response.delete_cookie(cookie_name, path="/", secure=secure, httponly=True, samesite="lax")
    return response


@router.get("/me")
async def me(request: Request, who: Admin = Depends(deps.signed_in)):
    return await _me(request, who.user, who.token)
