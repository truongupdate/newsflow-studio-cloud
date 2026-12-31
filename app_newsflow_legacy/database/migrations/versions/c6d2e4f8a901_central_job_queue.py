"""central job queue

Revision ID: c6d2e4f8a901
Revises: b4c7d8e9f012
Create Date: 2026-06-05 14:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c6d2e4f8a901"
down_revision: str | None = "b4c7d8e9f012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create durable job queue tables and job-aware log columns."""
    op.create_table(
        "jobs",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("type", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=512), nullable=False, server_default=""),
        sa.Column("source_article_id", sa.String(length=64), nullable=True),
        sa.Column("video_id", sa.String(length=64), nullable=True),
        sa.Column("account_id", sa.String(length=64), nullable=True),
        sa.Column("input_json", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("output_json", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("progress", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_retries", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_jobs_status_priority_created", "jobs", ["status", "priority", "created_at"])
    op.create_index("ix_jobs_type_status", "jobs", ["type", "status"])
    op.create_index("ix_jobs_video_id", "jobs", ["video_id"])
    op.create_index("ix_jobs_account_id", "jobs", ["account_id"])

    op.create_table(
        "job_dependencies",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("job_id", sa.String(length=64), nullable=False),
        sa.Column("depends_on_job_id", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["depends_on_job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("job_id", "depends_on_job_id", name="uq_job_dependency_edge"),
    )
    op.create_index("ix_job_dependencies_job_id", "job_dependencies", ["job_id"])
    op.create_index("ix_job_dependencies_depends_on", "job_dependencies", ["depends_on_job_id"])

    op.create_table(
        "resource_locks",
        sa.Column("id", sa.String(length=192), nullable=False),
        sa.Column("lock_type", sa.String(length=32), nullable=False),
        sa.Column("resource_id", sa.String(length=1024), nullable=False),
        sa.Column("job_id", sa.String(length=64), nullable=False),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("lock_type", "resource_id", name="uq_resource_lock"),
    )
    op.create_index("ix_resource_locks_job_id", "resource_locks", ["job_id"])

    with op.batch_alter_table("logs") as batch_op:
        batch_op.add_column(sa.Column("job_id", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("video_id", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("account_id", sa.String(length=64), nullable=True))
    op.create_index("ix_logs_job_created", "logs", ["job_id", "created_at"])
    op.create_index("ix_logs_video_created", "logs", ["video_id", "created_at"])
    op.create_index("ix_logs_account_created", "logs", ["account_id", "created_at"])


def downgrade() -> None:
    """Remove durable job queue tables and job-aware log columns."""
    op.drop_index("ix_logs_account_created", table_name="logs")
    op.drop_index("ix_logs_video_created", table_name="logs")
    op.drop_index("ix_logs_job_created", table_name="logs")
    with op.batch_alter_table("logs") as batch_op:
        batch_op.drop_column("account_id")
        batch_op.drop_column("video_id")
        batch_op.drop_column("job_id")
    op.drop_index("ix_resource_locks_job_id", table_name="resource_locks")
    op.drop_table("resource_locks")
    op.drop_index("ix_job_dependencies_depends_on", table_name="job_dependencies")
    op.drop_index("ix_job_dependencies_job_id", table_name="job_dependencies")
    op.drop_table("job_dependencies")
    op.drop_index("ix_jobs_account_id", table_name="jobs")
    op.drop_index("ix_jobs_video_id", table_name="jobs")
    op.drop_index("ix_jobs_type_status", table_name="jobs")
    op.drop_index("ix_jobs_status_priority_created", table_name="jobs")
    op.drop_table("jobs")
