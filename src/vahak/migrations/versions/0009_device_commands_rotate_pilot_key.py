"""Allow rotate_pilot_key command type in device_commands.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-08
"""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DELETE FROM device_commands WHERE type = 'rotate_pilot_key'")
    with op.batch_alter_table("device_commands") as batch:
        batch.drop_constraint(op.f("ck_device_commands_type"), type_="check")
        batch.create_check_constraint(
            op.f("ck_device_commands_type"),
            "type IN ('pause', 'resume', 'abort', 'fetch_page', 'push_pages', "
            "'purge_pages', 'rotate_pilot_key')",
        )


def downgrade() -> None:
    op.execute("DELETE FROM device_commands WHERE type = 'rotate_pilot_key'")
    with op.batch_alter_table("device_commands") as batch:
        batch.drop_constraint(op.f("ck_device_commands_type"), type_="check")
        batch.create_check_constraint(
            op.f("ck_device_commands_type"),
            "type IN ('pause', 'resume', 'abort', 'fetch_page', 'push_pages', 'purge_pages')",
        )
