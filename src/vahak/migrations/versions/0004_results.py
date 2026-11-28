"""results

Revision ID: 0004
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pages",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("attempt_id", sa.String(length=36), nullable=False),
        sa.Column("device_id", sa.String(length=36), nullable=False),
        sa.Column("client_uid", sa.String(length=64), nullable=False),
        sa.Column("url", sa.String(length=2048), nullable=False),
        sa.Column("final_url", sa.String(length=2048), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.Column("content_hash", sa.String(), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["org_id", "attempt_id"],
            ["attempts.org_id", "attempts.id"],
            name=op.f("fk_pages_org_id_attempt_id_attempts"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "device_id"],
            ["devices.org_id", "devices.id"],
            name=op.f("fk_pages_org_id_device_id_devices"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "job_id"],
            ["jobs.org_id", "jobs.id"],
            name=op.f("fk_pages_org_id_job_id_jobs"),
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name=op.f("fk_pages_org_id_orgs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pages")),
        sa.UniqueConstraint("attempt_id", name=op.f("uq_pages_attempt_id")),
        sa.UniqueConstraint("device_id", "client_uid", name=op.f("uq_pages_device_id_client_uid")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_pages_org_id_id")),
    )
    op.create_table(
        "page_copies",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("page_id", sa.String(length=36), nullable=False),
        sa.Column("location", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("device_id", sa.String(length=36), nullable=True),
        sa.Column("storage_target_id", sa.String(length=36), nullable=True),
        sa.Column("export_id", sa.String(length=36), nullable=True),
        sa.Column("purge_request_id", sa.String(length=36), nullable=True),
        sa.Column("object_key", sa.String(), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("stored_at", sa.DateTime(), nullable=True),
        sa.Column("downloaded_at", sa.DateTime(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "location IN ('device', 's3', 'server')", name=op.f("ck_page_copies_location")
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'stored', 'failed')", name=op.f("ck_page_copies_status")
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "device_id"],
            ["devices.org_id", "devices.id"],
            name=op.f("fk_page_copies_org_id_device_id_devices"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "page_id"],
            ["pages.org_id", "pages.id"],
            name=op.f("fk_page_copies_org_id_page_id_pages"),
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name=op.f("fk_page_copies_org_id_orgs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_page_copies")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_page_copies_org_id_id")),
    )
    op.create_index(
        "ix_pages_org_id_job_id_fetched_at",
        "pages",
        ["org_id", "job_id", "fetched_at"],
    )
    op.create_index(
        "ix_page_copies_org_id_page_id",
        "page_copies",
        ["org_id", "page_id"],
    )


def downgrade() -> None:
    op.drop_table("page_copies")
    op.drop_table("pages")
