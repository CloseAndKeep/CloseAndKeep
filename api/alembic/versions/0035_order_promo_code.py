"""the promo code used on an order

Revision ID: 0035_order_promo_code
Revises: 0034_gift_charges
Create Date: 2026-12-26
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0035_order_promo_code"
down_revision: Union[str, None] = "0034_gift_charges"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("order_placements") as batch:
        batch.add_column(sa.Column("promo_code", sa.String(length=64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("order_placements") as batch:
        batch.drop_column("promo_code")
