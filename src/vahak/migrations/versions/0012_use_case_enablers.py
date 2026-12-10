"""Use-case enablers: device tags, per-tag fan-out, logs, export modes, and CSV format.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-10
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("devices") as batch_op:
        batch_op.add_column(sa.Column("tags", sa.JSON(), nullable=False, server_default="[]"))

    with op.batch_alter_table("sources") as batch_op:
        batch_op.add_column(
            sa.Column("target_tags", sa.JSON(), nullable=False, server_default="[]")
        )
        batch_op.add_column(
            sa.Column("fanout_mode", sa.String(length=24), nullable=False, server_default="any_one")
        )
        batch_op.create_check_constraint(
            op.f("ck_sources_fanout_mode"), "fanout_mode IN ('any_one', 'per_tag')"
        )

    with op.batch_alter_table("jobs") as batch_op:
        batch_op.add_column(
            sa.Column(
                "on_complete_changed_only", sa.Boolean(), nullable=False, server_default=sa.false()
            )
        )
        batch_op.add_column(
            sa.Column(
                "on_complete_unwrap_json", sa.Boolean(), nullable=False, server_default=sa.false()
            )
        )
        batch_op.add_column(
            sa.Column("target_tags", sa.JSON(), nullable=False, server_default="[]")
        )
        batch_op.add_column(
            sa.Column("fanout_mode", sa.String(length=24), nullable=False, server_default="any_one")
        )
        batch_op.drop_constraint(op.f("ck_jobs_on_complete_export_format"), type_="check")
        batch_op.create_check_constraint(
            op.f("ck_jobs_on_complete_export_format"),
            "on_complete_export_format IN ('zip', 'jsonl', 'csv')",
        )
        batch_op.create_check_constraint(
            op.f("ck_jobs_fanout_mode"), "fanout_mode IN ('any_one', 'per_tag')"
        )

    with op.batch_alter_table("job_targets") as batch_op:
        batch_op.add_column(
            sa.Column("required_tag", sa.String(length=64), nullable=False, server_default="")
        )
        batch_op.drop_constraint(op.f("uq_job_targets_job_id_url"), type_="unique")
        batch_op.create_unique_constraint(
            op.f("uq_job_targets_job_id_url_required_tag"), ["job_id", "url", "required_tag"]
        )

    with op.batch_alter_table("attempts") as batch_op:
        batch_op.add_column(sa.Column("logs", sa.JSON(), nullable=False, server_default="[]"))

    with op.batch_alter_table("job_schedules") as batch_op:
        batch_op.add_column(
            sa.Column(
                "on_complete_changed_only", sa.Boolean(), nullable=False, server_default=sa.false()
            )
        )
        batch_op.add_column(
            sa.Column(
                "on_complete_unwrap_json", sa.Boolean(), nullable=False, server_default=sa.false()
            )
        )
        batch_op.add_column(
            sa.Column("target_tags", sa.JSON(), nullable=False, server_default="[]")
        )
        batch_op.add_column(
            sa.Column("fanout_mode", sa.String(length=24), nullable=False, server_default="any_one")
        )
        batch_op.drop_constraint(op.f("ck_job_schedules_on_complete_export_format"), type_="check")
        batch_op.create_check_constraint(
            op.f("ck_job_schedules_on_complete_export_format"),
            "on_complete_export_format IN ('zip', 'jsonl', 'csv')",
        )
        batch_op.create_check_constraint(
            op.f("ck_job_schedules_fanout_mode"), "fanout_mode IN ('any_one', 'per_tag')"
        )

    with op.batch_alter_table("pages") as batch_op:
        batch_op.add_column(
            sa.Column("required_tag", sa.String(length=64), nullable=False, server_default="")
        )
    op.create_index(
        op.f("ix_pages_org_id_url_required_tag_fetched_at"),
        "pages",
        ["org_id", "url", "required_tag", "fetched_at"],
    )

    with op.batch_alter_table("exports") as batch_op:
        batch_op.add_column(
            sa.Column("changed_only", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch_op.add_column(
            sa.Column("unwrap_json", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch_op.drop_constraint(op.f("ck_exports_format"), type_="check")
        batch_op.create_check_constraint(
            op.f("ck_exports_format"), "format IN ('zip', 'jsonl', 'csv')"
        )


def downgrade() -> None:
    with op.batch_alter_table("exports") as batch_op:
        batch_op.drop_constraint(op.f("ck_exports_format"), type_="check")
        batch_op.create_check_constraint(op.f("ck_exports_format"), "format IN ('zip', 'jsonl')")
        batch_op.drop_column("unwrap_json")
        batch_op.drop_column("changed_only")

    op.drop_index(op.f("ix_pages_org_id_url_required_tag_fetched_at"), table_name="pages")
    with op.batch_alter_table("pages") as batch_op:
        batch_op.drop_column("required_tag")

    with op.batch_alter_table("job_schedules") as batch_op:
        batch_op.drop_constraint(op.f("ck_job_schedules_fanout_mode"), type_="check")
        batch_op.drop_constraint(op.f("ck_job_schedules_on_complete_export_format"), type_="check")
        batch_op.create_check_constraint(
            op.f("ck_job_schedules_on_complete_export_format"),
            "on_complete_export_format IN ('zip', 'jsonl')",
        )
        batch_op.drop_column("fanout_mode")
        batch_op.drop_column("target_tags")
        batch_op.drop_column("on_complete_unwrap_json")
        batch_op.drop_column("on_complete_changed_only")

    with op.batch_alter_table("attempts") as batch_op:
        batch_op.drop_column("logs")

    with op.batch_alter_table("job_targets") as batch_op:
        batch_op.drop_constraint(op.f("uq_job_targets_job_id_url_required_tag"), type_="unique")
        batch_op.create_unique_constraint(op.f("uq_job_targets_job_id_url"), ["job_id", "url"])
        batch_op.drop_column("required_tag")

    with op.batch_alter_table("jobs") as batch_op:
        batch_op.drop_constraint(op.f("ck_jobs_fanout_mode"), type_="check")
        batch_op.drop_constraint(op.f("ck_jobs_on_complete_export_format"), type_="check")
        batch_op.create_check_constraint(
            op.f("ck_jobs_on_complete_export_format"),
            "on_complete_export_format IN ('zip', 'jsonl')",
        )
        batch_op.drop_column("fanout_mode")
        batch_op.drop_column("target_tags")
        batch_op.drop_column("on_complete_unwrap_json")
        batch_op.drop_column("on_complete_changed_only")

    with op.batch_alter_table("sources") as batch_op:
        batch_op.drop_constraint(op.f("ck_sources_fanout_mode"), type_="check")
        batch_op.drop_column("fanout_mode")
        batch_op.drop_column("target_tags")

    with op.batch_alter_table("devices") as batch_op:
        batch_op.drop_column("tags")
