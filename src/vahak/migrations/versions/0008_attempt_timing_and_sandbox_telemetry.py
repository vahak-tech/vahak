"""Add attempt scheduled_start_at and sandbox summary columns.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-08
"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("attempts", sa.Column("scheduled_start_at", sa.DateTime(), nullable=True))
    op.add_column("attempts", sa.Column("sandbox_exit_code", sa.Integer(), nullable=True))
    op.add_column(
        "attempts",
        sa.Column("sandbox_killed_by_limit", sa.String(length=32), nullable=True),
    )
    op.execute(
        "UPDATE attempts SET scheduled_start_at = started_at WHERE scheduled_start_at IS NULL"
    )


def downgrade() -> None:
    op.drop_column("attempts", "sandbox_killed_by_limit")
    op.drop_column("attempts", "sandbox_exit_code")
    op.drop_column("attempts", "scheduled_start_at")
