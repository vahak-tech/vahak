"""Run the Alembic migrations shipped inside the package."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from alembic import command
from alembic.config import Config as AlembicConfig
from sqlalchemy import Connection, create_engine
from sqlalchemy.ext.asyncio import create_async_engine

from vahak.config import database_backend_kind, normalize_database_url
from vahak.db import build_connect_args

SCRIPTS = Path(__file__).parent / "migrations"


def _to_sync_url(url: str) -> str:
    scheme = urlsplit(url).scheme.lower()
    if scheme == "sqlite+aiosqlite":
        return "sqlite" + url[len("sqlite+aiosqlite") :]
    return url


def _run_alembic(connection: Connection, revision: str, *, check_fk: bool) -> None:
    config = AlembicConfig()
    config.set_main_option("script_location", str(SCRIPTS))
    config.attributes["connection"] = connection
    command.upgrade(config, revision)
    if check_fk and connection.dialect.name == "sqlite":
        broken = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
        if broken:
            raise RuntimeError(f"foreign key check failed after migrating: {broken[:5]}")


def upgrade(
    target: Path | str,
    revision: str = "head",
    *,
    auth_token: str | None = None,
    ssl_mode: str | None = None,
) -> None:
    """Upgrade a local SQLite path or a database URL (`postgresql://`, `libsql://`, etc.)."""
    if isinstance(target, Path):
        target.parent.mkdir(parents=True, exist_ok=True)
        raw_url = f"sqlite:///{target}"
    else:
        raw_url = normalize_database_url(target)

    backend = database_backend_kind(raw_url)
    sync_url = _to_sync_url(raw_url)
    connect_args: dict[str, Any] = build_connect_args(
        raw_url, auth_token=auth_token, ssl_mode=ssl_mode
    )

    # asyncpg has no synchronous DBAPI entry point, so drive Alembic through run_sync.
    if urlsplit(sync_url).scheme.lower() in ("postgresql+asyncpg", "sqlite+aiolibsql"):

        async def _async_upgrade() -> None:
            engine = create_async_engine(sync_url, connect_args=connect_args)
            try:
                async with engine.begin() as conn:
                    await conn.run_sync(
                        _run_alembic,
                        revision,
                        check_fk=(backend == "sqlite"),
                    )
            finally:
                await engine.dispose()

        asyncio.run(_async_upgrade())
        return

    engine = create_engine(sync_url, connect_args=connect_args)
    try:
        with engine.connect() as connection:
            _run_alembic(connection, revision, check_fk=(backend == "sqlite"))
            connection.commit()
    finally:
        engine.dispose()
