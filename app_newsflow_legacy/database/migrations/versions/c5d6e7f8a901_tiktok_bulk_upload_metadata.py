"""add tiktok bulk upload metadata

Revision ID: c5d6e7f8a901
Revises: c6d2e4f8a901
Create Date: 2026-06-05 11:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c5d6e7f8a901"
down_revision: str | None = "c6d2e4f8a901"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Persist bulk posting metadata for TikTok queue, schedule, and history."""
    with op.batch_alter_table("tiktok_upload_queue") as batch_op:
        batch_op.add_column(sa.Column("group_name", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("video_hash", sa.String(length=64), nullable=True))
        batch_op.add_column(
            sa.Column(
                "delete_after_success",
                sa.Boolean(),
                server_default=sa.false(),
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column("max_retries", sa.Integer(), server_default="3", nullable=False)
        )
        batch_op.add_column(sa.Column("started_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("post_url", sa.String(length=1024), nullable=True))
    op.create_index(
        "ix_tiktok_upload_queue_video_hash",
        "tiktok_upload_queue",
        ["video_hash"],
    )

    with op.batch_alter_table("tiktok_upload_history") as batch_op:
        batch_op.add_column(sa.Column("group_name", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("video_hash", sa.String(length=64), nullable=True))
    op.create_index(
        "ix_tiktok_upload_history_video_hash",
        "tiktok_upload_history",
        ["video_hash"],
    )

    with op.batch_alter_table("tiktok_scheduled_posts") as batch_op:
        batch_op.add_column(sa.Column("group_name", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("video_hash", sa.String(length=64), nullable=True))
        batch_op.add_column(
            sa.Column(
                "delete_after_success",
                sa.Boolean(),
                server_default=sa.false(),
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column("max_retries", sa.Integer(), server_default="3", nullable=False)
        )


def downgrade() -> None:
    """Remove bulk TikTok posting metadata."""
    with op.batch_alter_table("tiktok_scheduled_posts") as batch_op:
        batch_op.drop_column("max_retries")
        batch_op.drop_column("delete_after_success")
        batch_op.drop_column("video_hash")
        batch_op.drop_column("group_name")

    op.drop_index("ix_tiktok_upload_history_video_hash", table_name="tiktok_upload_history")
    with op.batch_alter_table("tiktok_upload_history") as batch_op:
        batch_op.drop_column("video_hash")
        batch_op.drop_column("group_name")

    op.drop_index("ix_tiktok_upload_queue_video_hash", table_name="tiktok_upload_queue")
    with op.batch_alter_table("tiktok_upload_queue") as batch_op:
        batch_op.drop_column("post_url")
        batch_op.drop_column("finished_at")
        batch_op.drop_column("started_at")
        batch_op.drop_column("max_retries")
        batch_op.drop_column("delete_after_success")
        batch_op.drop_column("video_hash")
        batch_op.drop_column("group_name")
