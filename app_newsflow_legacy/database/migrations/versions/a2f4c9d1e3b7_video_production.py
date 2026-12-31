"""video production pipeline fields

Adds production-pipeline tracking to the videos table (progress, error message,
completion time, optional title) and a video_render_logs table recording each
render-pipeline stage event for the Video Queue detail panel.

Revision ID: a2f4c9d1e3b7
Revises: 1d7516f0e844
Create Date: 2026-05-31 20:10:00.000000

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a2f4c9d1e3b7"
down_revision: str | None = "1d7516f0e844"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add video pipeline columns and the render-log table."""
    with op.batch_alter_table("videos", schema=None) as batch_op:
        batch_op.add_column(sa.Column("title", sa.String(length=512), nullable=True))
        batch_op.add_column(
            sa.Column(
                "render_progress",
                sa.Float(),
                nullable=False,
                server_default="0.0",
            )
        )
        batch_op.add_column(sa.Column("error_message", sa.Text(), nullable=True))
        batch_op.add_column(
            sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True)
        )

    op.create_table(
        "video_render_logs",
        sa.Column("video_id", sa.Integer(), nullable=False),
        sa.Column(
            "stage",
            sa.Enum(
                "pending",
                "preparing",
                "summarizing",
                "generating_script",
                "generating_voice",
                "generating_subtitles",
                "collecting_assets",
                "rendering",
                "done",
                "failed",
                name="renderstatus",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("progress", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("level", sa.String(length=16), nullable=False, server_default="info"),
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["video_id"], ["videos.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("video_render_logs", schema=None) as batch_op:
        batch_op.create_index(
            "ix_video_render_logs_video_id", ["video_id"], unique=False
        )


def downgrade() -> None:
    """Remove the render-log table and the added video pipeline columns."""
    with op.batch_alter_table("video_render_logs", schema=None) as batch_op:
        batch_op.drop_index("ix_video_render_logs_video_id")
    op.drop_table("video_render_logs")

    with op.batch_alter_table("videos", schema=None) as batch_op:
        batch_op.drop_column("completed_at")
        batch_op.drop_column("error_message")
        batch_op.drop_column("render_progress")
        batch_op.drop_column("title")
