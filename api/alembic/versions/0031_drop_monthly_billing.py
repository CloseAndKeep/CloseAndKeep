"""drop monthly billing and spending limit fields

Monthly billing and the max spending limit were removed: month-end charges can
fail after gifts ship. `stripe_customer_id` and `stripe_default_payment_method_id`
are kept for the saved-card payment path.

Revision ID: 0031_drop_monthly_billing
Revises: 0030_address_link_analytics
Create Date: 2026-12-24
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0031_drop_monthly_billing"
down_revision: Union[str, None] = "0030_address_link_analytics"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index("ix_gift_orders_billing_period", table_name="gift_orders")
    op.drop_column("gift_orders", "billing_period")
    op.drop_column("users", "spending_limit_notified_at")
    op.drop_column("users", "max_spending_cents")
    op.drop_column("users", "billing_mode")


def downgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "billing_mode",
            sa.String(length=32),
            nullable=False,
            server_default="per_order",
        ),
    )
    op.add_column(
        "users",
        sa.Column("max_spending_cents", sa.Integer(), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column(
            "spending_limit_notified_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    op.add_column(
        "gift_orders",
        sa.Column("billing_period", sa.String(length=7), nullable=True),
    )
    op.create_index(
        "ix_gift_orders_billing_period",
        "gift_orders",
        ["billing_period"],
    )
