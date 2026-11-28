"""First run: the schema, the master key, and for self-hosted one org and admin."""

import asyncio
from uuid import UUID

from sqlalchemy import func, select

from vahak.auth.keys import ensure_master_key
from vahak.auth.passwords import hash_password
from vahak.config import SELF_HOSTED, Config
from vahak.db import Database
from vahak.ids import utcnow
from vahak.migrate import upgrade
from vahak.models import AdminSession, Org, User
from vahak.services import settings, trail


class SetupError(RuntimeError):
    pass


def migrate(config: Config) -> None:
    config.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    upgrade(config.database_path)
    ensure_master_key(config.secret_key_path)
    config.database_path.chmod(0o600)


async def has_org(config: Config) -> bool:
    db = Database(config.database_url)
    try:
        async with db.read() as session:
            return bool(await session.scalar(select(func.count()).select_from(Org)))
    finally:
        await db.dispose()


async def create_instance(
    config: Config, email: str, password: str, org_name: str = "My Vahak"
) -> UUID:
    """Self-hosted only: the one organisation and its admin."""
    password_hash = hash_password(password)
    db = Database(config.database_url)
    try:
        async with db.write() as session:
            if await session.scalar(select(func.count()).select_from(Org)):
                raise SetupError("This instance already has an organisation.")
            org = Org(name=org_name)
            session.add(org)
            await session.flush()
            session.add(
                User(org_id=org.id, email=email.strip().lower(), password_hash=password_hash)
            )
            await settings.put(session, settings.DEPLOYMENT_MODE, config.mode)
            await settings.put(session, settings.DEFAULT_ORG_ID, str(org.id))
            for key, value in settings.DEFAULTS.items():
                await settings.put(session, key, value)
            trail.record(session, org.id, "instance_created")
            return org.id
    finally:
        await db.dispose()


async def add_user(config: Config, email: str, password: str, *, read_only: bool) -> None:
    password_hash = hash_password(password)
    db = Database(config.database_url)
    try:
        async with db.write() as session:
            org_id = UUID(await settings.get(session, settings.DEFAULT_ORG_ID))
            if await session.scalar(select(User.id).where(User.email == email.strip().lower())):
                raise SetupError("That email already has an account.")
            session.add(
                User(
                    org_id=org_id,
                    email=email.strip().lower(),
                    password_hash=password_hash,
                    read_only=read_only,
                )
            )
            trail.record(session, org_id, "user_added", read_only=read_only)
    finally:
        await db.dispose()


async def reset_password(config: Config, email: str, password: str) -> None:
    """Also ends every session of the account."""
    password_hash = hash_password(password)
    db = Database(config.database_url)
    try:
        async with db.write() as session:
            user = await session.scalar(select(User).where(User.email == email.strip().lower()))
            if user is None:
                raise SetupError("No account has that email.")
            user.password_hash = password_hash
            sessions = await session.scalars(
                select(AdminSession).where(
                    AdminSession.org_id == user.org_id,
                    AdminSession.user_id == user.id,
                    AdminSession.revoked_at.is_(None),
                )
            )
            for row in sessions:
                row.revoked_at = utcnow()
            trail.record(
                session, user.org_id, "password_reset", object_type="user", object_id=user.id
            )
    finally:
        await db.dispose()


async def check_ready(config: Config, db: Database) -> None:
    """Startup guards. A server that would mix up modes or orgs does not start."""
    async with db.read() as session:
        mode = await settings.get(session, settings.DEPLOYMENT_MODE)
        if config.mode != SELF_HOSTED:
            if mode not in (None, config.mode):
                raise SetupError(f"This database belongs to a {mode} instance.")
            return
        if mode != SELF_HOSTED:
            raise SetupError("This instance is not set up. Run `vahak migrate`.")
        orgs = list(await session.scalars(select(Org.id)))
        default = await settings.get(session, settings.DEFAULT_ORG_ID)
        if len(orgs) != 1 or str(orgs[0]) != default:
            raise SetupError("A self-hosted instance needs exactly one organisation.")


def run(coroutine):
    return asyncio.run(coroutine)
