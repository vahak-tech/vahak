"""work

Revision ID: 0003
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sources",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("base_url", sa.String(), nullable=False),
        sa.Column("instruction", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("instruction_version", sa.Integer(), nullable=True),
        sa.Column("block_policy", sa.String(), nullable=False),
        sa.Column("store_on_server", sa.Boolean(), nullable=False),
        sa.Column("storage_target_id", sa.String(length=36), nullable=True),
        sa.Column("storage_mode", sa.String(), nullable=True),
        sa.Column("storage_interval", sa.Integer(), nullable=True),
        sa.Column("total_runs", sa.Integer(), nullable=False),
        sa.Column("last_run_at", sa.DateTime(), nullable=True),
        sa.Column("last_run_status", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("archived_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "block_policy IN ('auto', 'swap', 'other_source', 'queue', 'pause')",
            name=op.f("ck_sources_block_policy"),
        ),
        sa.CheckConstraint(
            "storage_mode IN ('reactive', 'periodic', 'one_time')",
            name=op.f("ck_sources_storage_mode"),
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name=op.f("fk_sources_org_id_orgs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sources")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_sources_org_id_id")),
    )
    op.create_table(
        "source_rate_limits",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("source_id", sa.String(length=36), nullable=False),
        sa.Column("scope", sa.String(), nullable=False),
        sa.Column("name", sa.String(length=253), nullable=False),
        sa.Column("min_interval_ms", sa.Integer(), nullable=False),
        sa.Column("max_concurrency", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "scope IN ('registrable_domain', 'host')", name=op.f("ck_source_rate_limits_scope")
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "source_id"],
            ["sources.org_id", "sources.id"],
            name=op.f("fk_source_rate_limits_org_id_source_id_sources"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id"], ["orgs.id"], name=op.f("fk_source_rate_limits_org_id_orgs")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_source_rate_limits")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_source_rate_limits_org_id_id")),
        sa.UniqueConstraint(
            "source_id", "scope", "name", name=op.f("uq_source_rate_limits_source_id_scope_name")
        ),
    )
    op.create_table(
        "bundles",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("manifest", sa.JSON(), nullable=False),
        sa.Column("signature", sa.String(), nullable=False),
        sa.Column("signing_key_fingerprint", sa.String(), nullable=False),
        sa.Column("created_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["org_id", "created_by_user_id"],
            ["users.org_id", "users.id"],
            name=op.f("fk_bundles_org_id_created_by_user_id_users"),
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name=op.f("fk_bundles_org_id_orgs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_bundles")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_bundles_org_id_id")),
        sa.UniqueConstraint("org_id", "sha256", name=op.f("uq_bundles_org_id_sha256")),
    )
    op.create_table(
        "jobs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("source_id", sa.String(length=36), nullable=False),
        sa.Column("parent_job_id", sa.String(length=36), nullable=True),
        sa.Column("instruction", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("instruction_version", sa.Integer(), nullable=True),
        sa.Column("bundle_id", sa.String(length=36), nullable=True),
        sa.Column("start_mode", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("requested_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("queued_at", sa.DateTime(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("total_pages", sa.Integer(), nullable=False),
        sa.Column("total_failed_urls", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.String(), nullable=True),
        sa.Column("parameters", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "start_mode IN ('after_endpoints', 'as_they_arrive')", name=op.f("ck_jobs_start_mode")
        ),
        sa.CheckConstraint(
            "status IN ('prepared', 'queued', 'running', 'paused', 'completed', 'partially_completed', 'aborted')",
            name=op.f("ck_jobs_status"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "bundle_id"],
            ["bundles.org_id", "bundles.id"],
            name=op.f("fk_jobs_org_id_bundle_id_bundles"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "parent_job_id"],
            ["jobs.org_id", "jobs.id"],
            name=op.f("fk_jobs_org_id_parent_job_id_jobs"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "requested_by_user_id"],
            ["users.org_id", "users.id"],
            name=op.f("fk_jobs_org_id_requested_by_user_id_users"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "source_id"],
            ["sources.org_id", "sources.id"],
            name=op.f("fk_jobs_org_id_source_id_sources"),
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name=op.f("fk_jobs_org_id_orgs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_jobs")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_jobs_org_id_id")),
    )
    op.create_table(
        "job_targets",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("url", sa.String(length=2048), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("attempts_made", sa.Integer(), nullable=False),
        sa.Column("origin", sa.String(), nullable=False),
        sa.Column("parsed_from_attempt_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("origin IN ('manual', 'parsed')", name=op.f("ck_job_targets_origin")),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed', 'ignored', 'blocked')",
            name=op.f("ck_job_targets_status"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "job_id"],
            ["jobs.org_id", "jobs.id"],
            name=op.f("fk_job_targets_org_id_job_id_jobs"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "parsed_from_attempt_id"],
            ["attempts.org_id", "attempts.id"],
            name=op.f("fk_job_targets_org_id_parsed_from_attempt_id_attempts"),
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name=op.f("fk_job_targets_org_id_orgs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_job_targets")),
        sa.UniqueConstraint("job_id", "url", name=op.f("uq_job_targets_job_id_url")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_job_targets_org_id_id")),
    )
    op.create_table(
        "attempts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("target_id", sa.String(length=36), nullable=False),
        sa.Column("device_id", sa.String(length=36), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("retry_of", sa.String(length=36), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("egress_ip", sa.String(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("kind", sa.String(), nullable=True),
        sa.Column("bytes_in", sa.Integer(), nullable=True),
        sa.Column("bytes_out", sa.Integer(), nullable=True),
        sa.Column("navigations_seen", sa.Integer(), nullable=True),
        sa.CheckConstraint("kind IN ('navigation', 'fetch')", name=op.f("ck_attempts_kind")),
        sa.CheckConstraint(
            "status IN ('running', 'succeeded', 'failed', 'aborted', 'lost')",
            name=op.f("ck_attempts_status"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "device_id"],
            ["devices.org_id", "devices.id"],
            name=op.f("fk_attempts_org_id_device_id_devices"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "job_id"],
            ["jobs.org_id", "jobs.id"],
            name=op.f("fk_attempts_org_id_job_id_jobs"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "retry_of"],
            ["attempts.org_id", "attempts.id"],
            name=op.f("fk_attempts_org_id_retry_of_attempts"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "target_id"],
            ["job_targets.org_id", "job_targets.id"],
            name=op.f("fk_attempts_org_id_target_id_job_targets"),
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name=op.f("fk_attempts_org_id_orgs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_attempts")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_attempts_org_id_id")),
        sa.UniqueConstraint("target_id", "number", name=op.f("uq_attempts_target_id_number")),
    )
    op.create_table(
        "rate_limit_state",
        sa.Column("scope", sa.String(), nullable=False),
        sa.Column("name", sa.String(length=253), nullable=False),
        sa.Column("egress_ip", sa.String(), nullable=False),
        sa.Column("last_request_at", sa.DateTime(), nullable=True),
        sa.Column("in_flight", sa.Integer(), nullable=False),
        sa.Column("backoff_until", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "scope IN ('registrable_domain', 'host')", name=op.f("ck_rate_limit_state_scope")
        ),
        sa.PrimaryKeyConstraint("scope", "name", "egress_ip", name=op.f("pk_rate_limit_state")),
    )
    op.create_table(
        "usage_counters",
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("period_start", sa.DateTime(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["org_id"], ["orgs.id"], name=op.f("fk_usage_counters_org_id_orgs")
        ),
        sa.PrimaryKeyConstraint("org_id", "period_start", name=op.f("pk_usage_counters")),
    )
    with op.batch_alter_table("devices") as batch_op:
        batch_op.create_foreign_key(
            op.f("fk_devices_org_id_assigned_job_id_jobs"),
            "jobs",
            ["org_id", "assigned_job_id"],
            ["org_id", "id"],
        )
    op.create_index(
        "ix_sources_org_id_archived_at",
        "sources",
        ["org_id", "archived_at"],
    )
    op.create_index(
        "ix_source_rate_limits_org_id_source_id",
        "source_rate_limits",
        ["org_id", "source_id"],
    )
    op.create_index(
        "ix_jobs_org_id_status_queued_at",
        "jobs",
        ["org_id", "status", "queued_at"],
    )
    op.create_index(
        "uq_jobs_parent_job_id",
        "jobs",
        ["parent_job_id"],
        unique=True,
        sqlite_where=sa.text("parent_job_id IS NOT NULL"),
        postgresql_where=sa.text("parent_job_id IS NOT NULL"),
    )
    op.create_index(
        "ix_job_targets_org_id_job_id_status_created_at",
        "job_targets",
        ["org_id", "job_id", "status", "created_at"],
    )
    op.create_index(
        "ix_attempts_org_id_job_id_started_at",
        "attempts",
        ["org_id", "job_id", "started_at"],
    )
    op.create_index(
        "ix_attempts_status_egress_ip",
        "attempts",
        ["status", "egress_ip"],
    )
    op.create_index(
        "uq_attempts_running_device",
        "attempts",
        ["device_id"],
        unique=True,
        sqlite_where=sa.text("status = 'running'"),
        postgresql_where=sa.text("status = 'running'"),
    )
    op.create_index(
        "uq_attempts_running_target",
        "attempts",
        ["target_id"],
        unique=True,
        sqlite_where=sa.text("status = 'running'"),
        postgresql_where=sa.text("status = 'running'"),
    )


def downgrade() -> None:
    with op.batch_alter_table("devices") as batch_op:
        batch_op.drop_constraint(op.f("fk_devices_org_id_assigned_job_id_jobs"), type_="foreignkey")
    op.drop_table("usage_counters")
    op.drop_table("rate_limit_state")
    op.drop_table("attempts")
    op.drop_table("job_targets")
    op.drop_table("jobs")
    op.drop_table("bundles")
    op.drop_table("source_rate_limits")
    op.drop_table("sources")
