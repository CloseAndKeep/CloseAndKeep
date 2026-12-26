"""gift_orders.pay_token: the code in a /pay link

Orders paid for in one Checkout share a token, so it is indexed but not unique.

Revision ID: 0032_pay_links
Revises: 0031_drop_monthly_billing
Create Date: 2026-12-26
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0032_pay_links"
down_revision: Union[str, None] = "0031_drop_monthly_billing"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("gift_orders", sa.Column("pay_token", sa.String(length=64), nullable=True))
    op.create_index("ix_gift_orders_pay_token", "gift_orders", ["pay_token"])


def downgrade() -> None:
    op.drop_index("ix_gift_orders_pay_token", table_name="gift_orders")
    op.drop_column("gift_orders", "pay_token")
