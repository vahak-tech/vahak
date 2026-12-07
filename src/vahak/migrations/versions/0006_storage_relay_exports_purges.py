"""storage_targets, page_bodies, relay_requests, exports and purge_requests

Revision ID: 0006
Revises: 0005
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "storage_targets",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("endpoint_url", sa.String(), nullable=True),
        sa.Column("region", sa.String(), nullable=False),
        sa.Column("bucket", sa.String(), nullable=False),
        sa.Column("prefix", sa.String(), nullable=False),
        sa.Column("access_key_id", sa.String(), nullable=False),
        sa.Column("secret_ciphertext", sa.String(), nullable=False),
        sa.Column("access_key_preview", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("archived_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint("kind IN ('s3')", name=op.f("ck_storage_targets_kind")),
        sa.ForeignKeyConstraint(
            ["org_id"], ["orgs.id"], name=op.f("fk_storage_targets_org_id_orgs")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_storage_targets")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_storage_targets_org_id_id")),
    )
    op.create_index(
        "ix_storage_targets_org_id_archived_at",
        "storage_targets",
        ["org_id", "archived_at"],
    )

    op.create_table(
        "page_bodies",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("page_id", sa.String(length=36), nullable=False),
        sa.Column("content_gzip", sa.LargeBinary(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["org_id", "page_id"],
            ["pages.org_id", "pages.id"],
            name=op.f("fk_page_bodies_org_id_page_id_pages"),
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name=op.f("fk_page_bodies_org_id_orgs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_page_bodies")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_page_bodies_org_id_id")),
    )
    op.create_index("uq_page_bodies_page_id", "page_bodies", ["page_id"], unique=True)

    op.create_table(
        "relay_requests",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("device_id", sa.String(length=36), nullable=False),
        sa.Column("page_id", sa.String(length=36), nullable=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("created_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("kind IN ('fetch', 'push')", name=op.f("ck_relay_requests_kind")),
        sa.CheckConstraint(
            "status IN ('pending', 'completed', 'expired', 'failed')",
            name=op.f("ck_relay_requests_status"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "created_by_user_id"],
            ["users.org_id", "users.id"],
            name=op.f("fk_relay_requests_org_id_created_by_user_id_users"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "device_id"],
            ["devices.org_id", "devices.id"],
            name=op.f("fk_relay_requests_org_id_device_id_devices"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "page_id"],
            ["pages.org_id", "pages.id"],
            name=op.f("fk_relay_requests_org_id_page_id_pages"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id"], ["orgs.id"], name=op.f("fk_relay_requests_org_id_orgs")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_relay_requests")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_relay_requests_org_id_id")),
    )
    op.create_index(
        "ix_relay_requests_org_id_status_expires_at",
        "relay_requests",
        ["org_id", "status", "expires_at"],
    )

    op.create_table(
        "exports",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=True),
        sa.Column("source_id", sa.String(length=36), nullable=True),
        sa.Column("storage_target_id", sa.String(length=36), nullable=True),
        sa.Column("format", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("object_key", sa.String(), nullable=True),
        sa.Column("local_path", sa.String(), nullable=True),
        sa.Column("total_pages", sa.Integer(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("created_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("format IN ('zip', 'jsonl')", name=op.f("ck_exports_format")),
        sa.CheckConstraint(
            "status IN ('pending', 'ready', 'failed')", name=op.f("ck_exports_status")
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "created_by_user_id"],
            ["users.org_id", "users.id"],
            name=op.f("fk_exports_org_id_created_by_user_id_users"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "job_id"],
            ["jobs.org_id", "jobs.id"],
            name=op.f("fk_exports_org_id_job_id_jobs"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "source_id"],
            ["sources.org_id", "sources.id"],
            name=op.f("fk_exports_org_id_source_id_sources"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "storage_target_id"],
            ["storage_targets.org_id", "storage_targets.id"],
            name=op.f("fk_exports_org_id_storage_target_id_storage_targets"),
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name=op.f("fk_exports_org_id_orgs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_exports")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_exports_org_id_id")),
    )
    op.create_index("ix_exports_org_id_created_at", "exports", ["org_id", "created_at"])

    op.create_table(
        "purge_requests",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("scope", sa.String(), nullable=False),
        sa.Column("target_id", sa.String(length=36), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("include_offloaded", sa.Boolean(), nullable=False),
        sa.Column("total_requested", sa.Integer(), nullable=False),
        sa.Column("deleted_count", sa.Integer(), nullable=False),
        sa.Column("created_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "scope IN ('page', 'job', 'source', 'device')", name=op.f("ck_purge_requests_scope")
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'completed', 'partial', 'failed')",
            name=op.f("ck_purge_requests_status"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "created_by_user_id"],
            ["users.org_id", "users.id"],
            name=op.f("fk_purge_requests_org_id_created_by_user_id_users"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id"], ["orgs.id"], name=op.f("fk_purge_requests_org_id_orgs")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_purge_requests")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_purge_requests_org_id_id")),
    )
    op.create_index(
        "ix_purge_requests_org_id_created_at", "purge_requests", ["org_id", "created_at"]
    )

    with op.batch_alter_table("device_commands") as batch:
        batch.drop_constraint(op.f("ck_device_commands_type"), type_="check")
        batch.create_check_constraint(
            op.f("ck_device_commands_type"),
            "type IN ('pause', 'resume', 'abort', 'set_proxy', 'fetch_page', 'push_pages', 'purge_pages')",
        )

    with op.batch_alter_table("sources") as batch:
        batch.create_foreign_key(
            op.f("fk_sources_org_id_storage_target_id_storage_targets"),
            "storage_targets",
            ["org_id", "storage_target_id"],
            ["org_id", "id"],
        )

    with op.batch_alter_table("page_copies") as batch:
        batch.create_foreign_key(
            op.f("fk_page_copies_org_id_storage_target_id_storage_targets"),
            "storage_targets",
            ["org_id", "storage_target_id"],
            ["org_id", "id"],
        )
        batch.create_foreign_key(
            op.f("fk_page_copies_org_id_export_id_exports"),
            "exports",
            ["org_id", "export_id"],
            ["org_id", "id"],
        )
        batch.create_foreign_key(
            op.f("fk_page_copies_org_id_purge_request_id_purge_requests"),
            "purge_requests",
            ["org_id", "purge_request_id"],
            ["org_id", "id"],
        )


def downgrade() -> None:
    with op.batch_alter_table("page_copies") as batch:
        batch.drop_constraint(
            op.f("fk_page_copies_org_id_purge_request_id_purge_requests"), type_="foreignkey"
        )
        batch.drop_constraint(op.f("fk_page_copies_org_id_export_id_exports"), type_="foreignkey")
        batch.drop_constraint(
            op.f("fk_page_copies_org_id_storage_target_id_storage_targets"), type_="foreignkey"
        )

    with op.batch_alter_table("sources") as batch:
        batch.drop_constraint(
            op.f("fk_sources_org_id_storage_target_id_storage_targets"), type_="foreignkey"
        )

    with op.batch_alter_table("device_commands") as batch:
        batch.drop_constraint(op.f("ck_device_commands_type"), type_="check")
        batch.create_check_constraint(
            op.f("ck_device_commands_type"),
            "type IN ('pause', 'resume', 'abort', 'set_proxy', 'fetch_page', 'push_pages')",
        )

    op.drop_index("ix_purge_requests_org_id_created_at", table_name="purge_requests")
    op.drop_table("purge_requests")
    op.drop_index("ix_exports_org_id_created_at", table_name="exports")
    op.drop_table("exports")
    op.drop_index("ix_relay_requests_org_id_status_expires_at", table_name="relay_requests")
    op.drop_table("relay_requests")
    op.drop_index("uq_page_bodies_page_id", table_name="page_bodies")
    op.drop_table("page_bodies")
    op.drop_index("ix_storage_targets_org_id_archived_at", table_name="storage_targets")
    op.drop_table("storage_targets")
