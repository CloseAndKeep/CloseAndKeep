"""drop mcp order drafts

Claude's gifts are saved as draft gift orders, so the separate drafts table is unused.

Revision ID: 0041_drop_mcp_order_drafts
Revises: 0039_promo_codes
Create Date: 2026-12-29
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0041_drop_mcp_order_drafts"
down_revision: Union[str, None] = "0039_promo_codes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_table("mcp_order_drafts")


def downgrade() -> None:
    op.create_table(
        "mcp_order_drafts",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("draft_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("summary", sa.String(length=2000), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("draft_id"),
    )
    op.create_index("ix_mcp_order_drafts_draft_id", "mcp_order_drafts", ["draft_id"])
    op.create_index("ix_mcp_order_drafts_user_id", "mcp_order_drafts", ["user_id"])
    op.create_index("ix_mcp_order_drafts_expires_at", "mcp_order_drafts", ["expires_at"])
