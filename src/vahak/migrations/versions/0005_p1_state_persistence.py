"""p1 state persistence: device.paused and rate_limit_state restart resilience

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "devices",
        sa.Column("paused", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "rate_limit_state",
        sa.Column("refusal_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    op.add_column(
        "rate_limit_state",
        sa.Column("crawl_delay_ms", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    op.add_column(
        "rate_limit_state",
        sa.Column("crawl_delay_until", sa.DateTime(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("rate_limit_state", "crawl_delay_until")
    op.drop_column("rate_limit_state", "crawl_delay_ms")
    op.drop_column("rate_limit_state", "refusal_count")
    op.drop_column("devices", "paused")
