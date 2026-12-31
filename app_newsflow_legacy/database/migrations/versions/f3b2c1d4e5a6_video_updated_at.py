"""add video updated_at (edit time)

Adds an ``updated_at`` timestamp column to the videos table so the Video Studio
queue can show when each video draft was last edited. The column refreshes on
every row update via the ORM ``onupdate`` hook.

Revision ID: f3b2c1d4e5a6
Revises: e9f1a2b3c4d5
Create Date: 2026-06-06 11:30:00.000000

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f3b2c1d4e5a6"
down_revision: str | None = "e9f1a2b3c4d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the updated_at column to the videos table.

    Existing rows are backfilled with ``created_at`` so the edit-time column is
    never empty for pre-existing drafts.
    """
    with op.batch_alter_table("videos", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            )
        )
    op.execute("UPDATE videos SET updated_at = created_at WHERE updated_at IS NULL")


def downgrade() -> None:
    """Remove the updated_at column from the videos table."""
    with op.batch_alter_table("videos", schema=None) as batch_op:
        batch_op.drop_column("updated_at")
