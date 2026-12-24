"""record the state of an order's saved-card charge

While Stripe hasn't settled an off-session charge (its answer was lost, or the
payment is processing), the orders must not be paid again or canceled. The
payment_intent webhook clears the in-flight columns when the charge settles.
A declined charge is recorded so the order shows that the seller must pay.

Revision ID: 0032_saved_card_charge_state
Revises: 0031_drop_monthly_billing
Create Date: 2026-12-24
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0032_saved_card_charge_state"
down_revision: Union[str, None] = "0031_drop_monthly_billing"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "gift_orders",
        sa.Column("saved_card_charge_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "gift_orders",
        sa.Column("saved_card_charge_key", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "gift_orders",
        sa.Column("saved_card_declined_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("gift_orders", "saved_card_declined_at")
    op.drop_column("gift_orders", "saved_card_charge_key")
    op.drop_column("gift_orders", "saved_card_charge_started_at")
