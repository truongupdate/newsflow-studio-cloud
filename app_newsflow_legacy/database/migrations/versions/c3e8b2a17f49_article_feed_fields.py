"""article feed metadata fields

Adds News Feed metadata to the articles table: a free-text ``country`` of
origin/coverage and JSON ``tags`` / ``keywords`` lists, surfaced in the article
detail panel and used by the feed's filters.

Revision ID: c3e8b2a17f49
Revises: a2f4c9d1e3b7
Create Date: 2026-05-31 21:30:00.000000

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c3e8b2a17f49"
down_revision: str | None = "a2f4c9d1e3b7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the country/tags/keywords columns to the articles table."""
    with op.batch_alter_table("articles", schema=None) as batch_op:
        batch_op.add_column(sa.Column("country", sa.String(length=64), nullable=True))
        batch_op.add_column(
            sa.Column("tags", sa.JSON(), nullable=False, server_default="[]")
        )
        batch_op.add_column(
            sa.Column("keywords", sa.JSON(), nullable=False, server_default="[]")
        )


def downgrade() -> None:
    """Remove the added article feed metadata columns."""
    with op.batch_alter_table("articles", schema=None) as batch_op:
        batch_op.drop_column("keywords")
        batch_op.drop_column("tags")
        batch_op.drop_column("country")
