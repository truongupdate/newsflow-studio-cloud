"""full tiktok bulk manager schema

Revision ID: d8e9f0a1b234
Revises: c7d8e9f0a123
Create Date: 2026-06-05 13:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d8e9f0a1b234"
down_revision: str | None = "c7d8e9f0a123"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

def upgrade() -> None:
    """Add persistent TikTok video management and bulk-run metadata."""
    op.create_table(
        "tiktok_videos",
        sa.Column("file_path", sa.String(length=1024), nullable=False),
        sa.Column("file_name", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("source_folder", sa.String(length=1024), nullable=True),
        sa.Column("file_size", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("video_hash", sa.String(length=64), nullable=True),
        sa.Column("caption", sa.Text(), nullable=False, server_default=""),
        sa.Column("hashtags", sa.Text(), nullable=True),
        sa.Column("mentions", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="not_posted"),
        sa.Column("assigned_groups", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("uploaded_path", sa.String(length=1024), nullable=True),
        sa.Column("moved_to_uploaded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_tiktok_videos_status", "tiktok_videos", ["status"])
    op.create_index("ix_tiktok_videos_video_hash", "tiktok_videos", ["video_hash"])
    op.create_index("ix_tiktok_videos_file_path", "tiktok_videos", ["file_path"])

    with op.batch_alter_table("tiktok_accounts") as batch_op:
        batch_op.add_column(sa.Column("profile_key", sa.String(length=1024), nullable=True))
        batch_op.add_column(
            sa.Column("daily_post_limit", sa.Integer(), server_default="0", nullable=False)
        )
        batch_op.add_column(sa.Column("last_error", sa.Text(), nullable=True))

    with op.batch_alter_table("tiktok_upload_queue") as batch_op:
        batch_op.add_column(
            sa.Column(
                "video_id",
                sa.Integer(),
                nullable=True,
            )
        )
        batch_op.add_column(sa.Column("scheduled_time", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("batch_id", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("distribution_mode", sa.String(length=64), nullable=True))
        batch_op.add_column(
            sa.Column("move_to_uploaded", sa.Boolean(), server_default=sa.false(), nullable=False)
        )
        batch_op.add_column(sa.Column("uploaded_dir", sa.String(length=1024), nullable=True))
    op.create_index(
        "ix_tiktok_upload_queue_account_status_time",
        "tiktok_upload_queue",
        ["account_id", "status", "scheduled_time"],
    )
    op.create_index(
        "ix_tiktok_upload_queue_scheduled_time",
        "tiktok_upload_queue",
        ["scheduled_time"],
    )
    op.create_index("ix_tiktok_upload_queue_batch_id", "tiktok_upload_queue", ["batch_id"])

    with op.batch_alter_table("tiktok_scheduled_posts") as batch_op:
        batch_op.add_column(
            sa.Column(
                "video_id",
                sa.Integer(),
                nullable=True,
            )
        )
        batch_op.add_column(sa.Column("batch_id", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("distribution_mode", sa.String(length=64), nullable=True))
        batch_op.add_column(
            sa.Column("move_to_uploaded", sa.Boolean(), server_default=sa.false(), nullable=False)
        )
        batch_op.add_column(sa.Column("uploaded_dir", sa.String(length=1024), nullable=True))
    op.create_index("ix_tiktok_scheduled_posts_batch_id", "tiktok_scheduled_posts", ["batch_id"])

    with op.batch_alter_table("tiktok_upload_history") as batch_op:
        batch_op.add_column(
            sa.Column(
                "queue_id",
                sa.Integer(),
                nullable=True,
            )
        )
        batch_op.add_column(
            sa.Column(
                "video_id",
                sa.Integer(),
                nullable=True,
            )
        )
        batch_op.add_column(sa.Column("batch_id", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("distribution_mode", sa.String(length=64), nullable=True))
    op.create_index(
        "ix_tiktok_upload_history_account_hash_status",
        "tiktok_upload_history",
        ["account_id", "video_hash", "status"],
    )
    op.create_index("ix_tiktok_upload_history_batch_id", "tiktok_upload_history", ["batch_id"])

def downgrade() -> None:
    """Remove full TikTok bulk manager schema additions."""
    op.drop_index("ix_tiktok_upload_history_batch_id", table_name="tiktok_upload_history")
    op.drop_index(
        "ix_tiktok_upload_history_account_hash_status",
        table_name="tiktok_upload_history",
    )
    with op.batch_alter_table("tiktok_upload_history") as batch_op:
        batch_op.drop_column("distribution_mode")
        batch_op.drop_column("batch_id")
        batch_op.drop_column("video_id")
        batch_op.drop_column("queue_id")

    op.drop_index("ix_tiktok_scheduled_posts_batch_id", table_name="tiktok_scheduled_posts")
    with op.batch_alter_table("tiktok_scheduled_posts") as batch_op:
        batch_op.drop_column("uploaded_dir")
        batch_op.drop_column("move_to_uploaded")
        batch_op.drop_column("distribution_mode")
        batch_op.drop_column("batch_id")
        batch_op.drop_column("video_id")

    op.drop_index("ix_tiktok_upload_queue_batch_id", table_name="tiktok_upload_queue")
    op.drop_index(
        "ix_tiktok_upload_queue_scheduled_time",
        table_name="tiktok_upload_queue",
    )
    op.drop_index(
        "ix_tiktok_upload_queue_account_status_time",
        table_name="tiktok_upload_queue",
    )
    with op.batch_alter_table("tiktok_upload_queue") as batch_op:
        batch_op.drop_column("uploaded_dir")
        batch_op.drop_column("move_to_uploaded")
        batch_op.drop_column("distribution_mode")
        batch_op.drop_column("batch_id")
        batch_op.drop_column("scheduled_time")
        batch_op.drop_column("video_id")

    with op.batch_alter_table("tiktok_accounts") as batch_op:
        batch_op.drop_column("last_error")
        batch_op.drop_column("daily_post_limit")
        batch_op.drop_column("profile_key")

    op.drop_index("ix_tiktok_videos_file_path", table_name="tiktok_videos")
    op.drop_index("ix_tiktok_videos_video_hash", table_name="tiktok_videos")
    op.drop_index("ix_tiktok_videos_status", table_name="tiktok_videos")
    op.drop_table("tiktok_videos")
