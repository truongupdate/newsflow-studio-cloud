"""article content blocks for image positioning

Adds a JSON ``content_blocks`` column to the articles table that stores an
ordered list of text paragraphs and image URLs in their original document
positions, enabling the View Full dialog to render images inline at the correct
location rather than dumping them all at the top.

Revision ID: d4f9a1b2c5e8
Revises: c3e8b2a17f49
Create Date: 2026-06-01 12:00:00.000000

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d4f9a1b2c5e8"
down_revision: str | None = "c3e8b2a17f49"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the content_blocks JSON column to the articles table."""
    with op.batch_alter_table("articles", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("content_blocks", sa.JSON(), nullable=False, server_default="[]")
        )


def downgrade() -> None:
    """Remove the content_blocks column."""
    with op.batch_alter_table("articles", schema=None) as batch_op:
        batch_op.drop_column("content_blocks")
