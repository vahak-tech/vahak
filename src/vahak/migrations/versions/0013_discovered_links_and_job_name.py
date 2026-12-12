"""Discovered links table, optional job name, and opt-in auto_follow_up.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-12
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("jobs") as batch_op:
        batch_op.add_column(sa.Column("name", sa.String(length=200), nullable=True))
        batch_op.add_column(
            sa.Column(
                "auto_follow_up",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )

    op.create_table(
        "job_discovered_links",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("url", sa.String(length=2048), nullable=False),
        sa.Column("discovered_from_url", sa.String(length=2048), nullable=True),
        sa.Column("source_attempt_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["orgs.id"],
            name=op.f("fk_job_discovered_links_org_id_orgs"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "job_id"],
            ["jobs.org_id", "jobs.id"],
            name=op.f("fk_job_discovered_links_org_id_job_id_jobs"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "source_attempt_id"],
            ["attempts.org_id", "attempts.id"],
            name=op.f("fk_job_discovered_links_org_id_source_attempt_id_attempts"),
            use_alter=True,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_job_discovered_links")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_job_discovered_links_org_id_id")),
        sa.UniqueConstraint("job_id", "url", name=op.f("uq_job_discovered_links_job_id_url")),
    )
    op.create_index(
        op.f("ix_job_discovered_links_org_id_job_id_created_at"),
        "job_discovered_links",
        ["org_id", "job_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_job_discovered_links_org_id_job_id_created_at"),
        table_name="job_discovered_links",
    )
    op.drop_table("job_discovered_links")

    with op.batch_alter_table("jobs") as batch_op:
        batch_op.drop_column("auto_follow_up")
        batch_op.drop_column("name")
