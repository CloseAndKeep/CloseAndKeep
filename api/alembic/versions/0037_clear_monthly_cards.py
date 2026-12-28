"""forget cards saved for monthly billing

Sellers saved those cards for month-end charges, not for the way cards are used
now, so they add one again. No columns change.

Revision ID: 0037_clear_monthly_cards
Revises: 0036_pending_signups
Create Date: 2026-12-27
"""
from typing import Sequence, Union

from alembic import op


revision: str = "0037_clear_monthly_cards"
down_revision: Union[str, None] = "0036_pending_signups"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("UPDATE users SET stripe_default_payment_method_id = NULL")


def downgrade() -> None:
    """The old ids are gone. Nothing needs them."""
