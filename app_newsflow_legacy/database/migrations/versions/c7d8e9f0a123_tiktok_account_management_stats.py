"""add tiktok account management stats

Revision ID: c7d8e9f0a123
Revises: c5d6e7f8a901
Create Date: 2026-06-05 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c7d8e9f0a123"
down_revision: str | None = "c5d6e7f8a901"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Persist account activation and posting statistics."""
    with op.batch_alter_table("tiktok_accounts") as batch_op:
        batch_op.add_column(
            sa.Column("is_enabled", sa.Boolean(), server_default=sa.true(), nullable=False)
        )
        batch_op.add_column(sa.Column("last_post_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(
            sa.Column("total_posts", sa.Integer(), server_default="0", nullable=False)
        )


def downgrade() -> None:
    """Remove account activation and posting statistics."""
    with op.batch_alter_table("tiktok_accounts") as batch_op:
        batch_op.drop_column("total_posts")
        batch_op.drop_column("last_post_at")
        batch_op.drop_column("is_enabled")
