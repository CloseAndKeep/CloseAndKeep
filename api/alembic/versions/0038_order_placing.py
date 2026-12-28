"""orders are drafts until the seller presses Place order on the review page

Placing an order records when it was placed, the price the seller saw and the card
to charge later.

Revision ID: 0038_order_placing
Revises: 0037_clear_monthly_cards
Create Date: 2026-12-27
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0038_order_placing"
down_revision: Union[str, None] = "0037_clear_monthly_cards"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("gift_orders", sa.Column("placed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("gift_orders", sa.Column("price_cents", sa.Integer(), nullable=True))
    op.add_column(
        "gift_orders", sa.Column("stripe_payment_method_id", sa.String(length=255), nullable=True)
    )
    # Unpaid orders nobody was emailed about yet become drafts, for the seller to place.
    op.execute(
        """
        UPDATE gift_orders
        SET status = 'draft',
            address_request_token = NULL,
            address_request_expires_at = NULL,
            redeem_code = NULL
        WHERE payment_status = 'pending'
          AND (
            status = 'pending_payment'
            OR (status = 'no_address' AND address_request_sent_at IS NULL)
          )
        """
    )


def downgrade() -> None:
    op.execute(
        "UPDATE gift_orders SET status = 'pending_payment' WHERE status IN ('draft', 'ready', 'needs_card')"
    )
    op.drop_column("gift_orders", "stripe_payment_method_id")
    op.drop_column("gift_orders", "price_cents")
    op.drop_column("gift_orders", "placed_at")
