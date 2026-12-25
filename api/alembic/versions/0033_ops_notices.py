"""ops alerts already sent, keyed so retries of one event email ops once

Checkout Sessions created before the saved-card release carry only
gift_order_ids metadata. If one is completed after the release, the app can't
fulfill it, so ops is emailed once per session to settle it by hand.

Revision ID: 0033_ops_notices
Revises: 0032_saved_card_charge_state
Create Date: 2026-12-24
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0033_ops_notices"
down_revision: Union[str, None] = "0032_saved_card_charge_state"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ops_notices",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("key", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key", name="uq_ops_notices_key"),
    )


def downgrade() -> None:
    op.drop_table("ops_notices")
