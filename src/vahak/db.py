"""Dual-dialect async database layer: local SQLite, remote SQLite (Turso/libSQL), and PostgreSQL."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from sqlalchemy import create_engine as create_sync_engine
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session, sessionmaker

from vahak.config import database_backend_kind, normalize_database_url

if TYPE_CHECKING:
    from vahak.config import Config

ASYNC_SQLITE_DRIVERS = {"aiosqlite", "aiolibsql"}


def _driver_name(url: str) -> str:
    scheme = urlsplit(url).scheme.lower()
    return scheme.split("+", 1)[1] if "+" in scheme else ""


def _is_sync_only_url(url: str) -> bool:
    scheme = urlsplit(url).scheme.lower()
    driver = _driver_name(url)
    if scheme.startswith("sqlite"):
        return driver != "" and driver not in ASYNC_SQLITE_DRIVERS
    return False


def build_connect_args(
    url: str,
    *,
    auth_token: str | None = None,
    ssl_mode: str | None = None,
) -> dict[str, Any]:
    """Build dialect-specific DBAPI connection arguments safely."""
    args: dict[str, Any] = {}
    backend = database_backend_kind(url)
    driver = _driver_name(url)
    if backend == "remote_sqlite" and auth_token and "libsql" in driver:
        args["auth_token"] = auth_token
    if backend == "postgresql" and ssl_mode:
        if driver == "asyncpg":
            args["ssl"] = ssl_mode
        else:
            args["sslmode"] = ssl_mode
    return args


def _attach_sqlite_listeners(sync_engine: Engine, *, is_local: bool) -> None:
    @event.listens_for(sync_engine, "connect")
    def _on_connect(dbapi_connection, _record):
        if is_local:
            # Stop local aiosqlite issuing BEGIN so Database.write() controls BEGIN IMMEDIATE.
            dbapi_connection.isolation_level = None
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA busy_timeout=10000")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()
            return
        # Remote SQLite (Turso/libSQL/etc.): best-effort foreign_keys without forcing local WAL.
        try:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()
        except Exception:
            pass

    if is_local:

        @event.listens_for(sync_engine, "begin")
        def _on_begin(connection):
            sql = connection.get_execution_options().get("sqlite_begin", "BEGIN")
            connection.exec_driver_sql(sql)


def create_engine(
    url: str,
    *,
    auth_token: str | None = None,
    pool_size: int = 5,
    max_overflow: int = 10,
    ssl_mode: str | None = None,
) -> AsyncEngine:
    """Create a configured AsyncEngine for SQLite, remote async SQLite, or PostgreSQL."""
    normalized = normalize_database_url(url)
    backend = database_backend_kind(normalized)
    connect_args = build_connect_args(normalized, auth_token=auth_token, ssl_mode=ssl_mode)
    if backend == "postgresql":
        return create_async_engine(
            normalized,
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_pre_ping=True,
            connect_args=connect_args,
        )
    kwargs: dict[str, Any] = {"connect_args": connect_args}
    if backend == "remote_sqlite":
        kwargs["pool_pre_ping"] = True
    engine = create_async_engine(normalized, **kwargs)
    _attach_sqlite_listeners(engine.sync_engine, is_local=(backend == "sqlite"))
    return engine


class _SyncSessionAdapter:
    """AsyncSession-compatible facade wrapping a sync Session for sync remote SQLite drivers."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self.sync_session = session

    def get_bind(self, *args, **kwargs):
        return self._session.get_bind(*args, **kwargs)

    def add(self, instance: Any) -> None:
        self._session.add(instance)

    def add_all(self, instances: Any) -> None:
        self._session.add_all(instances)

    async def get(self, entity: Any, ident: Any, **kwargs) -> Any:
        return await asyncio.to_thread(self._session.get, entity, ident, **kwargs)

    async def execute(self, statement: Any, *args, **kwargs) -> Any:
        return await asyncio.to_thread(self._session.execute, statement, *args, **kwargs)

    async def scalar(self, statement: Any, *args, **kwargs) -> Any:
        return await asyncio.to_thread(self._session.scalar, statement, *args, **kwargs)

    async def scalars(self, statement: Any, *args, **kwargs) -> Any:
        return await asyncio.to_thread(self._session.scalars, statement, *args, **kwargs)

    async def delete(self, instance: Any) -> None:
        await asyncio.to_thread(self._session.delete, instance)

    async def flush(self, objects: Any = None) -> None:
        await asyncio.to_thread(self._session.flush, objects)

    async def refresh(self, instance: Any, **kwargs) -> None:
        await asyncio.to_thread(self._session.refresh, instance, **kwargs)

    async def commit(self) -> None:
        await asyncio.to_thread(self._session.commit)

    async def rollback(self) -> None:
        await asyncio.to_thread(self._session.rollback)

    async def close(self) -> None:
        await asyncio.to_thread(self._session.close)


class Database:
    def __init__(
        self,
        url: str,
        *,
        auth_token: str | None = None,
        pool_size: int = 5,
        max_overflow: int = 10,
        ssl_mode: str | None = None,
    ) -> None:
        normalized = normalize_database_url(url)
        self.url = normalized
        self.backend = database_backend_kind(normalized)
        self.dialect_name = "postgresql" if self.backend == "postgresql" else "sqlite"
        self._sync_mode = _is_sync_only_url(normalized)
        self._write_lock = asyncio.Lock() if self._sync_mode else None

        if self._sync_mode:
            connect_args = build_connect_args(normalized, auth_token=auth_token, ssl_mode=ssl_mode)
            sync_engine = create_sync_engine(
                normalized, pool_pre_ping=True, connect_args=connect_args
            )
            _attach_sqlite_listeners(sync_engine, is_local=False)
            self._sync_engine: Engine | None = sync_engine
            self.engine: AsyncEngine | Engine = sync_engine
            self._sync_sessions = sessionmaker(sync_engine, expire_on_commit=False)
            self._sessions = None
        else:
            self._sync_engine = None
            self.engine = create_engine(
                normalized,
                auth_token=auth_token,
                pool_size=pool_size,
                max_overflow=max_overflow,
                ssl_mode=ssl_mode,
            )
            self._sync_sessions = None
            self._sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    @classmethod
    def from_config(cls, config: Config) -> Database:
        return cls(
            config.database_url,
            auth_token=config.database_auth_token,
            pool_size=config.database_pool_size,
            max_overflow=config.database_max_overflow,
            ssl_mode=config.database_ssl_mode,
        )

    @asynccontextmanager
    async def read(self) -> AsyncIterator[AsyncSession | _SyncSessionAdapter]:
        if self._sync_sessions is not None:
            raw = await asyncio.to_thread(self._sync_sessions)
            adapter = _SyncSessionAdapter(raw)
            try:
                yield adapter
            finally:
                await adapter.close()
            return
        assert self._sessions is not None
        async with self._sessions() as session:
            yield session

    @asynccontextmanager
    async def write(self) -> AsyncIterator[AsyncSession | _SyncSessionAdapter]:
        """Transactional write scope.

        Uses ``BEGIN IMMEDIATE`` on local SQLite, standard ACID transactions on PostgreSQL,
        and serialized async thread-dispatched transactions on sync remote SQLite dialects.
        """
        if self._sync_sessions is not None:
            assert self._write_lock is not None
            async with self._write_lock:
                raw = await asyncio.to_thread(self._sync_sessions)
                adapter = _SyncSessionAdapter(raw)
                try:
                    yield adapter
                    await adapter.commit()
                except BaseException:
                    await adapter.rollback()
                    raise
                finally:
                    await adapter.close()
            return

        assert self._sessions is not None
        async with self._sessions() as session:
            if self.backend == "sqlite":
                await session.connection(execution_options={"sqlite_begin": "BEGIN IMMEDIATE"})
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    async def dispose(self) -> None:
        if self._sync_engine is not None:
            await asyncio.to_thread(self._sync_engine.dispose)
        else:
            assert isinstance(self.engine, AsyncEngine)
            await self.engine.dispose()
