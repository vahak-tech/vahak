"""Tests for dual-dialect database support: local SQLite default, remote SQLite, and PostgreSQL."""

from __future__ import annotations

import asyncio
import io
import os
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from sqlalchemy import Boolean, Column, MetaData, Table, create_engine, schema, select
from sqlalchemy.dialects import postgresql

from vahak import setup
from vahak.app import create_app
from vahak.commercial.schedules import service as schedule_service
from vahak.config import (
    Config,
    database_backend_kind,
    normalize_database_url,
    redact_database_url,
)
from vahak.db import Database, build_connect_args
from vahak.ids import utcnow
from vahak.migrate import SCRIPTS
from vahak.models import Base, JobSchedule
from vahak.models.work import Attempt, Job
from vahak.services import jobs, rate_limits


def test_config_database_url_defaults_normalization_and_redaction(tmp_path, monkeypatch):
    # Default when VAHAK_DATABASE_URL is unset stays local SQLite.
    for var in (
        "VAHAK_DATABASE_URL",
        "VAHAK_DATABASE_AUTH_TOKEN",
        "VAHAK_DATABASE_SSL_MODE",
        "VAHAK_DATABASE_POOL_SIZE",
        "VAHAK_DATABASE_MAX_OVERFLOW",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("VAHAK_DATA_DIR", str(tmp_path / "data"))

    default_cfg = Config.from_env()
    assert default_cfg.database_backend == "sqlite"
    assert default_cfg.is_local_sqlite is True
    assert default_cfg.database_url.startswith("sqlite+aiosqlite:///")

    # PostgreSQL schemes + SSL + pool options.
    monkeypatch.setenv("VAHAK_DATABASE_URL", "postgres://vahak:s3cr3t@db.example.com:5432/vahak")
    monkeypatch.setenv("VAHAK_DATABASE_SSL_MODE", "require")
    monkeypatch.setenv("VAHAK_DATABASE_POOL_SIZE", "12")
    monkeypatch.setenv("VAHAK_DATABASE_MAX_OVERFLOW", "4")
    pg_cfg = Config.from_env()
    assert pg_cfg.database_backend == "postgresql"
    assert pg_cfg.is_local_sqlite is False
    assert pg_cfg.database_url.startswith("postgresql+")
    assert pg_cfg.database_url.endswith("@db.example.com:5432/vahak")
    assert pg_cfg.database_pool_size == 12
    assert pg_cfg.database_max_overflow == 4
    assert build_connect_args(pg_cfg.database_url, ssl_mode=pg_cfg.database_ssl_mode) in (
        {"sslmode": "require"},
        {"ssl": "require"},
    )
    assert build_connect_args(
        "postgresql+asyncpg://u:p@db.example.com/vahak", ssl_mode="verify-full"
    ) == {"ssl": "verify-full"}
    assert redact_database_url(pg_cfg.database_url).endswith(":***@db.example.com:5432/vahak")

    # Remote SQLite (Turso / libSQL / rqlite).
    monkeypatch.setenv("VAHAK_DATABASE_URL", "libsql://vahak-prod.turso.io?authToken=topsecret")
    monkeypatch.setenv("VAHAK_DATABASE_AUTH_TOKEN", "env-token")
    turso_cfg = Config.from_env()
    assert turso_cfg.database_backend == "remote_sqlite"
    assert turso_cfg.is_local_sqlite is False
    assert turso_cfg.database_url == "sqlite+libsql://vahak-prod.turso.io?authToken=topsecret"
    assert "topsecret" not in redact_database_url(turso_cfg.database_url)
    assert build_connect_args(turso_cfg.database_url, auth_token=turso_cfg.database_auth_token) == {
        "auth_token": "env-token"
    }

    assert (
        normalize_database_url("sqlite:///C:/tmp/local.db") == "sqlite+aiosqlite:///C:/tmp/local.db"
    )
    assert database_backend_kind("rqlite://rqlite.internal:4001") == "remote_sqlite"
    assert database_backend_kind("sqlite+aiolibsql://edge.turso.io") == "remote_sqlite"


def test_postgresql_partial_indexes_migrations_and_locking_sql(capsys):
    pg = postgresql.dialect()

    # Partial unique indexes must include WHERE clause on PostgreSQL DDL.
    jobs_idx = next(i for i in Job.__table__.indexes if i.name == "uq_jobs_parent_job_id")
    att_target_idx = next(
        i for i in Attempt.__table__.indexes if i.name == "uq_attempts_running_target"
    )
    att_dev_idx = next(
        i for i in Attempt.__table__.indexes if i.name == "uq_attempts_running_device"
    )
    for idx in (jobs_idx, att_target_idx, att_dev_idx):
        ddl = str(schema.CreateIndex(idx).compile(dialect=pg))
        assert "WHERE" in ddl, ddl

    # Offline PostgreSQL SQL generation across all migrations 0001..0011 must succeed
    # and emit valid PostgreSQL DDL + partial WHERE indexes + boolean literals.
    cfg = AlembicConfig()
    cfg.set_main_option("script_location", str(SCRIPTS))
    cfg.set_main_option("sqlalchemy.url", "postgresql+psycopg://localhost/vahak")
    command.upgrade(cfg, "head", sql=True)
    sql_out = capsys.readouterr().out
    assert "CREATE TABLE orgs" in sql_out
    assert (
        "CREATE UNIQUE INDEX uq_jobs_parent_job_id ON jobs (parent_job_id) "
        "WHERE parent_job_id IS NOT NULL" in sql_out
    )
    assert "WHERE allow_concurrent IS TRUE" in sql_out
    assert "allow_concurrent = 1" not in sql_out

    # Compile SELECT / UPDATE locking statements on PostgreSQL dialect cleanly.
    sched_stmt = (
        select(JobSchedule)
        .where(JobSchedule.enabled.is_(True), JobSchedule.next_run_at <= utcnow())
        .with_for_update(skip_locked=True)
    )
    compiled_sched = str(sched_stmt.compile(dialect=pg))
    assert "FOR UPDATE SKIP LOCKED" in compiled_sched
    _ = (io, Column, MetaData, Table, Boolean, schedule_service)


async def test_sync_remote_sqlite_adapter_end_to_end(tmp_path):
    """Verify sync-dialect SQLite path (`sqlite+pysqlite://`) via setup.migrate & create_app."""
    db_file = tmp_path / "remote_sim.db"
    sync_url = f"sqlite+pysqlite:///{db_file.as_posix()}"

    cfg = Config(data_dir=tmp_path / "data", database_url_override=sync_url)
    assert cfg.database_backend == "sqlite"
    assert cfg.is_local_sqlite is True
    setup.migrate(cfg)
    db = Database(sync_url)
    assert db._sync_mode is True

    await setup.create_instance(cfg, "admin@example.test", "Correct-Horse-9", "RemoteSQLiteOrg")
    assert await setup.has_org(cfg) is True

    app = create_app(cfg)
    state = app.state.vahak
    try:
        async with state.db.write() as session:
            # _entry_for_write must handle both insert and existing-row lock cleanly.
            r1 = await rate_limits._entry_for_write(session, "host", "example.com", "198.51.100.1")
            r2 = await rate_limits._entry_for_write(session, "host", "example.com", "198.51.100.1")
            assert r1.name == r2.name == "example.com"

        async with state.db.read() as session:
            from vahak.models import Org

            org = await session.scalar(select(Org))
            assert org is not None
            assert org.name == "RemoteSQLiteOrg"
    finally:
        await state.db.dispose()
        await db.dispose()


async def test_concurrent_rate_limit_entry_upsert_is_idempotent(state):
    """Concurrent callers creating the same rate_limit_state row must not hit IntegrityError."""

    async def touch():
        async with state.db.write() as session:
            return await rate_limits._entry_for_write(
                session, "host", "concurrent.example.com", "203.0.113.99"
            )

    rows = await asyncio.gather(*(touch() for _ in range(5)))
    assert all(r.name == "concurrent.example.com" for r in rows)


@pytest.mark.skipif(
    not os.environ.get("VAHAK_TEST_POSTGRES_URL"),
    reason="Set VAHAK_TEST_POSTGRES_URL to run live PostgreSQL integration tests.",
)
async def test_live_postgresql_migrations_and_workflow(tmp_path):
    pg_url = os.environ["VAHAK_TEST_POSTGRES_URL"]
    cfg = Config(data_dir=tmp_path / "pgdata", database_url_override=pg_url)
    assert cfg.database_backend == "postgresql"
    assert cfg.is_local_sqlite is False

    setup.migrate(cfg)
    if not await setup.has_org(cfg):
        await setup.create_instance(cfg, "pgadmin@example.test", "Correct-Horse-9", "PGOrg")

    db = Database.from_config(cfg)
    try:
        async with db.write() as session:
            from vahak.models import Org, Source, User

            org = await session.scalar(select(Org).limit(1))
            user = await session.scalar(select(User).limit(1))
            assert org is not None and user is not None
            src = Source(org_id=org.id, name="PGSrc", base_url="https://pg.example.com")
            session.add(src)
            await session.flush()
            job = await jobs.create(
                session,
                org.id,
                user.id,
                src.id,
                ["https://pg.example.com/1", "https://pg.example.com/2"],
                start=True,
            )
            assert isinstance(job.id, UUID)
            row = await rate_limits._entry_for_write(
                session, "host", "pg.example.com", "198.51.100.7"
            )
            assert row.in_flight == 0
    finally:
        await db.dispose()
    _ = command, create_engine, Base
