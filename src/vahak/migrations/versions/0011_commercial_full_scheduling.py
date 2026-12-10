"""Full commercial scheduling: timezones, windows, jitter, policies, and run history.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-09
"""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("job_schedules", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("timezone", sa.String(length=64), nullable=False, server_default="UTC")
        )
        batch_op.add_column(
            sa.Column("jitter_seconds", sa.Integer(), nullable=False, server_default="0")
        )
        batch_op.add_column(sa.Column("starts_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("ends_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("max_runs", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column("run_count", sa.Integer(), nullable=False, server_default="0")
        )
        batch_op.add_column(sa.Column("quiet_window_start", sa.String(length=5), nullable=True))
        batch_op.add_column(sa.Column("quiet_window_end", sa.String(length=5), nullable=True))
        batch_op.add_column(
            sa.Column("quiet_window_policy", sa.String(), nullable=False, server_default="skip")
        )
        batch_op.add_column(
            sa.Column("overlap_policy", sa.String(), nullable=False, server_default="skip")
        )
        batch_op.add_column(
            sa.Column("misfire_policy", sa.String(), nullable=False, server_default="run_once")
        )
        batch_op.add_column(sa.Column("misfire_grace_seconds", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column("queued_runs", sa.Integer(), nullable=False, server_default="0")
        )
        batch_op.add_column(sa.Column("max_consecutive_failures", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column("consecutive_failures", sa.Integer(), nullable=False, server_default="0")
        )
        batch_op.add_column(sa.Column("last_status", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("last_error", sa.String(length=500), nullable=True))
        batch_op.add_column(sa.Column("paused_reason", sa.String(length=120), nullable=True))
        batch_op.add_column(sa.Column("next_slot_at", sa.DateTime(), nullable=True))
        batch_op.create_check_constraint(
            op.f("ck_job_schedules_quiet_window_policy"),
            "quiet_window_policy IN ('skip', 'defer')",
        )
        batch_op.create_check_constraint(
            op.f("ck_job_schedules_overlap_policy"),
            "overlap_policy IN ('skip', 'allow', 'queue', 'cancel_previous')",
        )
        batch_op.create_check_constraint(
            op.f("ck_job_schedules_misfire_policy"),
            "misfire_policy IN ('skip', 'run_once', 'catchup')",
        )

    op.execute("UPDATE job_schedules SET next_slot_at = next_run_at WHERE next_slot_at IS NULL")
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            "UPDATE job_schedules SET overlap_policy = 'allow' WHERE allow_concurrent IS TRUE"
        )
    else:
        op.execute("UPDATE job_schedules SET overlap_policy = 'allow' WHERE allow_concurrent = 1")

    op.create_table(
        "schedule_runs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("schedule_id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=True),
        sa.Column("scheduled_for", sa.DateTime(), nullable=False),
        sa.Column("triggered_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("trigger_kind", sa.String(), nullable=False),
        sa.Column("outcome", sa.String(), nullable=False),
        sa.Column("skip_reason", sa.String(length=120), nullable=True),
        sa.Column("drift_ms", sa.Integer(), nullable=True),
        sa.Column("resolved_parameters", sa.JSON(), nullable=False),
        sa.Column("error", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "trigger_kind IN ('scheduled', 'manual', 'catchup', 'queued')",
            name=op.f("ck_schedule_runs_trigger_kind"),
        ),
        sa.CheckConstraint(
            "outcome IN ('triggered', 'completed', 'partially_completed', 'failed', 'aborted', 'skipped')",
            name=op.f("ck_schedule_runs_outcome"),
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name=op.f("fk_schedule_runs_org_id_orgs")),
        sa.ForeignKeyConstraint(
            ["org_id", "schedule_id"],
            ["job_schedules.org_id", "job_schedules.id"],
            name=op.f("fk_schedule_runs_org_id_schedule_id_job_schedules"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "job_id"],
            ["jobs.org_id", "jobs.id"],
            name=op.f("fk_schedule_runs_org_id_job_id_jobs"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_schedule_runs")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_schedule_runs_org_id_id")),
    )
    op.create_index(
        "ix_schedule_runs_org_id_schedule_id_scheduled_for",
        "schedule_runs",
        ["org_id", "schedule_id", "scheduled_for"],
    )
    op.create_index("ix_schedule_runs_org_id_job_id", "schedule_runs", ["org_id", "job_id"])


def downgrade() -> None:
    op.drop_index("ix_schedule_runs_org_id_job_id", table_name="schedule_runs")
    op.drop_index("ix_schedule_runs_org_id_schedule_id_scheduled_for", table_name="schedule_runs")
    op.drop_table("schedule_runs")

    with op.batch_alter_table("job_schedules", schema=None) as batch_op:
        batch_op.drop_constraint(op.f("ck_job_schedules_misfire_policy"), type_="check")
        batch_op.drop_constraint(op.f("ck_job_schedules_overlap_policy"), type_="check")
        batch_op.drop_constraint(op.f("ck_job_schedules_quiet_window_policy"), type_="check")
        batch_op.drop_column("next_slot_at")
        batch_op.drop_column("paused_reason")
        batch_op.drop_column("last_error")
        batch_op.drop_column("last_status")
        batch_op.drop_column("consecutive_failures")
        batch_op.drop_column("max_consecutive_failures")
        batch_op.drop_column("queued_runs")
        batch_op.drop_column("misfire_grace_seconds")
        batch_op.drop_column("misfire_policy")
        batch_op.drop_column("overlap_policy")
        batch_op.drop_column("quiet_window_policy")
        batch_op.drop_column("quiet_window_end")
        batch_op.drop_column("quiet_window_start")
        batch_op.drop_column("run_count")
        batch_op.drop_column("max_runs")
        batch_op.drop_column("ends_at")
        batch_op.drop_column("starts_at")
        batch_op.drop_column("jitter_seconds")
        batch_op.drop_column("timezone")
