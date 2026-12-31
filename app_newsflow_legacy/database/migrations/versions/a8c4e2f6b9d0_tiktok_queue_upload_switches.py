"""persist tiktok queue upload switches

Revision ID: a8c4e2f6b9d0
Revises: f2a6c9d0e1b3
Create Date: 2026-06-04 13:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a8c4e2f6b9d0"
down_revision: str | None = "f2a6c9d0e1b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Keep TikTok upload switches on queued jobs until processing."""
    with op.batch_alter_table("tiktok_upload_queue") as batch_op:
        batch_op.add_column(
            sa.Column(
                "comments_enabled",
                sa.Boolean(),
                server_default=sa.true(),
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "duet_enabled",
                sa.Boolean(),
                server_default=sa.true(),
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "stitch_enabled",
                sa.Boolean(),
                server_default=sa.true(),
                nullable=False,
            )
        )


def downgrade() -> None:
    """Remove queued TikTok upload switches."""
    with op.batch_alter_table("tiktok_upload_queue") as batch_op:
        batch_op.drop_column("stitch_enabled")
        batch_op.drop_column("duet_enabled")
        batch_op.drop_column("comments_enabled")
