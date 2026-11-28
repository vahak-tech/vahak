"""devices

Revision ID: 0002
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # devices.assigned_job_id gains its foreign key in 0003, once jobs exists.
    op.create_table(
        "devices",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("egress_ip", sa.String(), nullable=True),
        sa.Column("egress_ip_seen_at", sa.DateTime(), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(), nullable=True),
        sa.Column("protocol_version", sa.String(), nullable=True),
        sa.Column("vahan_version", sa.String(), nullable=True),
        sa.Column("platform", sa.String(), nullable=True),
        sa.Column("capabilities", sa.JSON(), nullable=False),
        sa.Column("owner_name", sa.String(), nullable=True),
        sa.Column("owner_contact", sa.String(), nullable=True),
        sa.Column("owner_note", sa.String(), nullable=True),
        sa.Column("purge_mode", sa.String(), nullable=False),
        sa.Column("assigned_job_id", sa.String(length=36), nullable=True),
        sa.Column("sandbox_status", sa.String(), nullable=True),
        sa.Column("pinned_key_fingerprint", sa.String(), nullable=True),
        sa.Column("paired_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "purge_mode IN ('off', 'periodic', 'reactive')", name=op.f("ck_devices_purge_mode")
        ),
        sa.CheckConstraint(
            "sandbox_status IN ('ok', 'unavailable', 'unsafe', 'disabled_by_owner')",
            name=op.f("ck_devices_sandbox_status"),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'paired', 'revoked')", name=op.f("ck_devices_status")
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name=op.f("fk_devices_org_id_orgs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_devices")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_devices_org_id_id")),
        sa.UniqueConstraint("org_id", "name", name=op.f("uq_devices_org_id_name")),
    )
    op.create_table(
        "device_tokens",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("device_id", sa.String(length=36), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["org_id", "device_id"],
            ["devices.org_id", "devices.id"],
            name=op.f("fk_device_tokens_org_id_device_id_devices"),
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name=op.f("fk_device_tokens_org_id_orgs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_device_tokens")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_device_tokens_org_id_id")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_device_tokens_token_hash")),
    )
    op.create_table(
        "pairing_codes",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("device_id", sa.String(length=36), nullable=False),
        sa.Column("origin", sa.String(), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("used_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("approved_at", sa.DateTime(), nullable=True),
        sa.Column("approved_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("failed_attempts", sa.Integer(), nullable=False),
        sa.Column("created_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("delivered_via", sa.String(), nullable=True),
        sa.Column("delivered_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "origin IN ('pilot', 'owner_request')", name=op.f("ck_pairing_codes_origin")
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "approved_by_user_id"],
            ["users.org_id", "users.id"],
            name=op.f("fk_pairing_codes_org_id_approved_by_user_id_users"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "created_by_user_id"],
            ["users.org_id", "users.id"],
            name=op.f("fk_pairing_codes_org_id_created_by_user_id_users"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "device_id"],
            ["devices.org_id", "devices.id"],
            name=op.f("fk_pairing_codes_org_id_device_id_devices"),
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name=op.f("fk_pairing_codes_org_id_orgs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pairing_codes")),
        sa.UniqueConstraint("code_hash", name=op.f("uq_pairing_codes_code_hash")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_pairing_codes_org_id_id")),
    )
    op.create_table(
        "device_commands",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("device_id", sa.String(length=36), nullable=False),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("created_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("acked_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'delivered', 'acked', 'expired')",
            name=op.f("ck_device_commands_status"),
        ),
        sa.CheckConstraint(
            "type IN ('pause', 'resume', 'abort', 'set_proxy', 'fetch_page', 'push_pages')",
            name=op.f("ck_device_commands_type"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "created_by_user_id"],
            ["users.org_id", "users.id"],
            name=op.f("fk_device_commands_org_id_created_by_user_id_users"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "device_id"],
            ["devices.org_id", "devices.id"],
            name=op.f("fk_device_commands_org_id_device_id_devices"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id"], ["orgs.id"], name=op.f("fk_device_commands_org_id_orgs")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_device_commands")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_device_commands_org_id_id")),
    )
    op.create_table(
        "heartbeats",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("device_id", sa.String(length=36), nullable=False),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.Column("cpu_percent", sa.Float(), nullable=False),
        sa.Column("ram_percent", sa.Float(), nullable=False),
        sa.Column("active_job_id", sa.String(length=36), nullable=True),
        sa.ForeignKeyConstraint(
            ["org_id", "device_id"],
            ["devices.org_id", "devices.id"],
            name=op.f("fk_heartbeats_org_id_device_id_devices"),
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name=op.f("fk_heartbeats_org_id_orgs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_heartbeats")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_heartbeats_org_id_id")),
    )
    op.create_index(
        "ix_device_tokens_org_id_device_id",
        "device_tokens",
        ["org_id", "device_id"],
    )
    op.create_index(
        "ix_pairing_codes_org_id_device_id",
        "pairing_codes",
        ["org_id", "device_id"],
    )
    op.create_index(
        "ix_device_commands_org_id_device_id_status",
        "device_commands",
        ["org_id", "device_id", "status"],
    )
    op.create_index(
        "ix_heartbeats_org_id_device_id_at",
        "heartbeats",
        ["org_id", "device_id", "at"],
    )


def downgrade() -> None:
    op.drop_table("heartbeats")
    op.drop_table("device_commands")
    op.drop_table("pairing_codes")
    op.drop_table("device_tokens")
    op.drop_table("devices")
