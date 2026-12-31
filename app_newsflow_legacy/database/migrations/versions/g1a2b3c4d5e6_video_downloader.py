"""add multi-platform video downloader tables

Revision ID: g1a2b3c4d5e6
Revises: f4c1d2e3a4b5
Create Date: 2026-06-17 21:00:00.000000

Creates tables backing the "Tải video đa nền tảng" feature: download jobs,
sources, history, and saved presets. Idempotent: skips creation when a table
already exists so re-running the migration on a partially upgraded DB is safe.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "g1a2b3c4d5e6"
down_revision: str | None = "f4c1d2e3a4b5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _has_table(name: str) -> bool:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    return name in inspector.get_table_names()


def upgrade() -> None:
    """Create the multi-platform downloader tables."""
    if not _has_table("download_jobs"):
        op.create_table(
            "download_jobs",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("original_url", sa.Text(), nullable=False),
            sa.Column("normalized_url", sa.Text(), nullable=True),
            sa.Column("extractor", sa.String(length=64), nullable=True),
            sa.Column("video_id", sa.String(length=255), nullable=True),
            sa.Column("title", sa.Text(), nullable=True),
            sa.Column("uploader", sa.String(length=255), nullable=True),
            sa.Column("playlist", sa.String(length=255), nullable=True),
            sa.Column("thumbnail", sa.Text(), nullable=True),
            sa.Column("output_path", sa.Text(), nullable=True),
            sa.Column("output_dir", sa.Text(), nullable=True),
            sa.Column("status", sa.String(length=32), nullable=False, server_default="queued"),
            sa.Column("progress", sa.Float(), nullable=False, server_default="0"),
            sa.Column("downloaded_bytes", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("total_bytes", sa.Integer(), nullable=True),
            sa.Column("speed", sa.Float(), nullable=True),
            sa.Column("eta", sa.Integer(), nullable=True),
            sa.Column("requested_format", sa.String(length=255), nullable=True),
            sa.Column("final_format", sa.String(length=64), nullable=True),
            sa.Column("error_code", sa.String(length=64), nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("options_json", sa.JSON(), nullable=True),
            sa.Column("source_id", sa.Integer(), nullable=True),
            sa.Column("duration", sa.Integer(), nullable=True),
            sa.Column("upload_date", sa.String(length=16), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
        )
        op.create_index(
            "ix_download_jobs_status", "download_jobs", ["status"]
        )
        op.create_index(
            "ix_download_jobs_video_id", "download_jobs", ["video_id"]
        )
        op.create_index(
            "ix_download_jobs_normalized_url", "download_jobs", ["normalized_url"]
        )

    if not _has_table("download_sources"):
        op.create_table(
            "download_sources",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("name", sa.String(length=255), nullable=True),
            sa.Column("url", sa.Text(), nullable=False),
            sa.Column("extractor", sa.String(length=64), nullable=True),
            sa.Column("is_enabled", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("limit_count", sa.Integer(), nullable=True),
            sa.Column("start_index", sa.Integer(), nullable=True),
            sa.Column("end_index", sa.Integer(), nullable=True),
            sa.Column("order", sa.String(length=32), nullable=False, server_default="newest"),
            sa.Column("date_after", sa.String(length=16), nullable=True),
            sa.Column("date_before", sa.String(length=16), nullable=True),
            sa.Column("skip_live", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("only_finished_live", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("min_duration", sa.Integer(), nullable=True),
            sa.Column("max_duration", sa.Integer(), nullable=True),
            sa.Column("options_json", sa.JSON(), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
        )

    if not _has_table("download_history"):
        op.create_table(
            "download_history",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("job_id", sa.Integer(), nullable=True),
            sa.Column("title", sa.Text(), nullable=True),
            sa.Column("url", sa.Text(), nullable=False),
            sa.Column("extractor", sa.String(length=64), nullable=True),
            sa.Column("uploader", sa.String(length=255), nullable=True),
            sa.Column("output_path", sa.Text(), nullable=True),
            sa.Column("thumbnail", sa.Text(), nullable=True),
            sa.Column("status", sa.String(length=32), nullable=False, server_default="completed"),
            sa.Column("file_size", sa.Integer(), nullable=True),
            sa.Column("duration", sa.Integer(), nullable=True),
            sa.Column("quality", sa.String(length=64), nullable=True),
            sa.Column("error_code", sa.String(length=64), nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
        )
        op.create_index("ix_download_history_job_id", "download_history", ["job_id"])

    if not _has_table("download_presets"):
        op.create_table(
            "download_presets",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("name", sa.String(length=255), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("options_json", sa.JSON(), nullable=False),
            sa.Column("is_builtin", sa.Integer(), nullable=False, server_default="0"),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
        )


def downgrade() -> None:
    """Drop the multi-platform downloader tables."""
    for table in ("download_history", "download_presets", "download_sources", "download_jobs"):
        if _has_table(table):
            op.drop_table(table)
