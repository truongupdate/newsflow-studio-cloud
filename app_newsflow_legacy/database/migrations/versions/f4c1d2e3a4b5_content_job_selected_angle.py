"""add selected angle metadata to content jobs

Revision ID: f4c1d2e3a4b5
Revises: f3b2c1d4e5a6
Create Date: 2026-06-07 09:30:00.000000

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f4c1d2e3a4b5"
down_revision: str | None = "f3b2c1d4e5a6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add nullable selected-angle metadata for old and new jobs."""
    with op.batch_alter_table("content_jobs", schema=None) as batch_op:
        batch_op.add_column(sa.Column("selected_angle", sa.JSON(), nullable=True))


def downgrade() -> None:
    """Remove selected-angle metadata from content jobs."""
    with op.batch_alter_table("content_jobs", schema=None) as batch_op:
        batch_op.drop_column("selected_angle")
