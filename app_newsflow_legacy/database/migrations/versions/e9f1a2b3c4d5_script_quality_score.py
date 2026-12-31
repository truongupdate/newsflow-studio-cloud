"""add script quality_score

Adds a ``quality_score`` column to the scripts table so the 0-10 quality score
computed at generation time survives a reload from the database. Without it the
Content Studio showed every persisted variant as ``0.0/10 - Poor`` after the
article was reselected.

Revision ID: e9f1a2b3c4d5
Revises: d8e9f0a1b234
Create Date: 2026-06-06 10:30:00.000000

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e9f1a2b3c4d5"
down_revision: str | None = "d8e9f0a1b234"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the quality_score column to the scripts table."""
    with op.batch_alter_table("scripts", schema=None) as batch_op:
        batch_op.add_column(sa.Column("quality_score", sa.Float(), nullable=True))


def downgrade() -> None:
    """Remove the quality_score column from the scripts table."""
    with op.batch_alter_table("scripts", schema=None) as batch_op:
        batch_op.drop_column("quality_score")
