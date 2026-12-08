"""Phase B: job schedules, content-hash change detection, completion sinks, and alerts.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-08
"""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "job_schedules",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("source_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("interval_seconds", sa.Integer(), nullable=True),
        sa.Column("cron_expr", sa.String(length=120), nullable=True),
        sa.Column("urls", sa.JSON(), nullable=False),
        sa.Column("parameters", sa.JSON(), nullable=False),
        sa.Column("allow_concurrent", sa.Boolean(), nullable=False),
        sa.Column("on_complete_export_format", sa.String(), nullable=True),
        sa.Column("on_complete_storage_target_id", sa.String(length=36), nullable=True),
        sa.Column("on_complete_webhook_url", sa.String(length=2048), nullable=True),
        sa.Column("on_complete_webhook_secret_ciphertext", sa.String(), nullable=True),
        sa.Column("next_run_at", sa.DateTime(), nullable=False),
        sa.Column("last_run_at", sa.DateTime(), nullable=True),
        sa.Column("last_job_id", sa.String(length=36), nullable=True),
        sa.Column("created_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("kind IN ('interval', 'cron')", name=op.f("ck_job_schedules_kind")),
        sa.CheckConstraint(
            "on_complete_export_format IN ('zip', 'jsonl')",
            name=op.f("ck_job_schedules_on_complete_export_format"),
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name=op.f("fk_job_schedules_org_id_orgs")),
        sa.ForeignKeyConstraint(
            ["org_id", "source_id"],
            ["sources.org_id", "sources.id"],
            name=op.f("fk_job_schedules_org_id_source_id_sources"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "on_complete_storage_target_id"],
            ["storage_targets.org_id", "storage_targets.id"],
            name=op.f("fk_job_schedules_org_id_on_complete_storage_target_id_storage_targets"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "created_by_user_id"],
            ["users.org_id", "users.id"],
            name=op.f("fk_job_schedules_org_id_created_by_user_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_job_schedules")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_job_schedules_org_id_id")),
    )
    op.create_index("ix_job_schedules_org_id_source_id", "job_schedules", ["org_id", "source_id"])
    op.create_index(
        "ix_job_schedules_enabled_next_run_at", "job_schedules", ["enabled", "next_run_at"]
    )

    op.create_table(
        "alert_channels",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("events", sa.JSON(), nullable=False),
        sa.Column("source_id", sa.String(length=36), nullable=True),
        sa.Column("endpoint_url", sa.String(length=2048), nullable=True),
        sa.Column("secret_ciphertext", sa.String(), nullable=True),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("created_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('webhook', 'slack', 'discord', 'email')",
            name=op.f("ck_alert_channels_kind"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id"], ["orgs.id"], name=op.f("fk_alert_channels_org_id_orgs")
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "created_by_user_id"],
            ["users.org_id", "users.id"],
            name=op.f("fk_alert_channels_org_id_created_by_user_id_users"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "source_id"],
            ["sources.org_id", "sources.id"],
            name=op.f("fk_alert_channels_org_id_source_id_sources"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_alert_channels")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_alert_channels_org_id_id")),
    )
    op.create_index("ix_alert_channels_org_id_enabled", "alert_channels", ["org_id", "enabled"])

    op.create_table(
        "alert_deliveries",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("channel_id", sa.String(length=36), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("error", sa.String(length=500), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("status IN ('sent', 'failed')", name=op.f("ck_alert_deliveries_status")),
        sa.ForeignKeyConstraint(
            ["org_id"], ["orgs.id"], name=op.f("fk_alert_deliveries_org_id_orgs")
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "channel_id"],
            ["alert_channels.org_id", "alert_channels.id"],
            name=op.f("fk_alert_deliveries_org_id_channel_id_alert_channels"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_alert_deliveries")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_alert_deliveries_org_id_id")),
    )
    op.create_index(
        "ix_alert_deliveries_org_id_channel_id_created_at",
        "alert_deliveries",
        ["org_id", "channel_id", "created_at"],
    )

    op.add_column("devices", sa.Column("offline_alerted_at", sa.DateTime(), nullable=True))

    with op.batch_alter_table("pages") as batch:
        batch.add_column(sa.Column("previous_page_id", sa.String(length=36), nullable=True))
        batch.add_column(sa.Column("previous_hash", sa.String(), nullable=True))
        batch.add_column(sa.Column("changed", sa.Boolean(), nullable=True))
        batch.create_foreign_key(
            op.f("fk_pages_org_id_previous_page_id_pages"),
            "pages",
            ["org_id", "previous_page_id"],
            ["org_id", "id"],
        )
        batch.create_index("ix_pages_org_id_url_fetched_at", ["org_id", "url", "fetched_at"])

    with op.batch_alter_table("jobs") as batch:
        batch.add_column(sa.Column("schedule_id", sa.String(length=36), nullable=True))
        batch.add_column(sa.Column("on_complete_export_format", sa.String(), nullable=True))
        batch.add_column(
            sa.Column("on_complete_storage_target_id", sa.String(length=36), nullable=True)
        )
        batch.add_column(
            sa.Column("on_complete_webhook_url", sa.String(length=2048), nullable=True)
        )
        batch.add_column(
            sa.Column("on_complete_webhook_secret_ciphertext", sa.String(), nullable=True)
        )
        batch.add_column(
            sa.Column(
                "completion_sink_pending", sa.Boolean(), nullable=False, server_default=sa.false()
            )
        )
        batch.create_check_constraint(
            op.f("ck_jobs_on_complete_export_format"),
            "on_complete_export_format IN ('zip', 'jsonl')",
        )
        batch.create_foreign_key(
            op.f("fk_jobs_org_id_schedule_id_job_schedules"),
            "job_schedules",
            ["org_id", "schedule_id"],
            ["org_id", "id"],
        )
        batch.create_foreign_key(
            op.f("fk_jobs_org_id_on_complete_storage_target_id_storage_targets"),
            "storage_targets",
            ["org_id", "on_complete_storage_target_id"],
            ["org_id", "id"],
        )


def downgrade() -> None:
    with op.batch_alter_table("jobs") as batch:
        batch.drop_constraint(
            op.f("fk_jobs_org_id_on_complete_storage_target_id_storage_targets"), type_="foreignkey"
        )
        batch.drop_constraint(op.f("fk_jobs_org_id_schedule_id_job_schedules"), type_="foreignkey")
        batch.drop_constraint(op.f("ck_jobs_on_complete_export_format"), type_="check")
        batch.drop_column("completion_sink_pending")
        batch.drop_column("on_complete_webhook_secret_ciphertext")
        batch.drop_column("on_complete_webhook_url")
        batch.drop_column("on_complete_storage_target_id")
        batch.drop_column("on_complete_export_format")
        batch.drop_column("schedule_id")

    with op.batch_alter_table("pages") as batch:
        batch.drop_index("ix_pages_org_id_url_fetched_at")
        batch.drop_constraint(op.f("fk_pages_org_id_previous_page_id_pages"), type_="foreignkey")
        batch.drop_column("changed")
        batch.drop_column("previous_hash")
        batch.drop_column("previous_page_id")

    op.drop_column("devices", "offline_alerted_at")

    op.drop_index("ix_alert_deliveries_org_id_channel_id_created_at", table_name="alert_deliveries")
    op.drop_table("alert_deliveries")

    op.drop_index("ix_alert_channels_org_id_enabled", table_name="alert_channels")
    op.drop_table("alert_channels")

    op.drop_index("ix_job_schedules_enabled_next_run_at", table_name="job_schedules")
    op.drop_index("ix_job_schedules_org_id_source_id", table_name="job_schedules")
    op.drop_table("job_schedules")
