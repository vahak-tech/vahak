"""Drop obsolete usage_counters billing table and set_proxy command type.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-08
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_table("usage_counters")
    op.execute("DELETE FROM device_commands WHERE type = 'set_proxy'")
    with op.batch_alter_table("device_commands") as batch:
        batch.drop_constraint(op.f("ck_device_commands_type"), type_="check")
        batch.create_check_constraint(
            op.f("ck_device_commands_type"),
            "type IN ('pause', 'resume', 'abort', 'fetch_page', 'push_pages', 'purge_pages')",
        )


def downgrade() -> None:
    with op.batch_alter_table("device_commands") as batch:
        batch.drop_constraint(op.f("ck_device_commands_type"), type_="check")
        batch.create_check_constraint(
            op.f("ck_device_commands_type"),
            "type IN ('pause', 'resume', 'abort', 'set_proxy', 'fetch_page', 'push_pages', 'purge_pages')",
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
