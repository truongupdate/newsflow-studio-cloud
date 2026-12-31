"""add tiktok account groups

Revision ID: b4c7d8e9f012
Revises: a8c4e2f6b9d0
Create Date: 2026-06-05 10:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b4c7d8e9f012"
down_revision: str | None = "a8c4e2f6b9d0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

def upgrade() -> None:
    """Persist optional management groups for TikTok accounts."""
    with op.batch_alter_table("tiktok_accounts") as batch_op:
        batch_op.add_column(sa.Column("group_name", sa.String(length=255), nullable=True))
    op.create_index(
        "ix_tiktok_accounts_group_name",
        "tiktok_accounts",
        ["group_name"],
    )

def downgrade() -> None:
    """Remove TikTok account group metadata."""
    op.drop_index("ix_tiktok_accounts_group_name", table_name="tiktok_accounts")
    with op.batch_alter_table("tiktok_accounts") as batch_op:
        batch_op.drop_column("group_name")
