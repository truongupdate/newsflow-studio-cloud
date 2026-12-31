"""content jobs table for AI content queue

Creates the ``content_jobs`` table that stores Content Jobs — units of AI
content production for the batch Rewrite workflow (Requirements 22–24). Each
job tracks its pipeline status, progress, and generated result.

Revision ID: e5a7b3c2d1f9
Revises: d4f9a1b2c5e8
Create Date: 2026-06-01 18:00:00.000000

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e5a7b3c2d1f9"
down_revision: str | None = "d4f9a1b2c5e8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the content_jobs table with indexes."""
    op.create_table(
        "content_jobs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("article_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="waiting"),
        sa.Column("current_step", sa.String(length=32), nullable=False, server_default="queued"),
        sa.Column("progress", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("duration_type", sa.String(length=16), nullable=False, server_default="medium_30"),
        sa.Column("template", sa.String(length=32), nullable=False, server_default="tiktok_news"),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("script_text", sa.Text(), nullable=True),
        sa.Column("caption", sa.Text(), nullable=True),
        sa.Column("hashtags", sa.JSON(), nullable=True),
        sa.Column("keywords", sa.JSON(), nullable=True),
        sa.Column("thumbnail_text", sa.Text(), nullable=True),
        sa.Column("images", sa.JSON(), nullable=True),
        sa.Column("timeline", sa.JSON(), nullable=True),
        sa.Column("script_id", sa.Integer(), nullable=True),
        sa.Column("video_id", sa.Integer(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["article_id"], ["articles.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["script_id"], ["scripts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["video_id"], ["videos.id"], ondelete="SET NULL"),
    )
    op.create_index("ix_content_jobs_status", "content_jobs", ["status"])
    op.create_index("ix_content_jobs_article_id", "content_jobs", ["article_id"])
    op.create_index("ix_content_jobs_status_created", "content_jobs", ["status", "created_at"])


def downgrade() -> None:
    """Drop the content_jobs table and its indexes."""
    op.drop_index("ix_content_jobs_status_created", table_name="content_jobs")
    op.drop_index("ix_content_jobs_article_id", table_name="content_jobs")
    op.drop_index("ix_content_jobs_status", table_name="content_jobs")
    op.drop_table("content_jobs")
