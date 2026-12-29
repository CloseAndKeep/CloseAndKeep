"""promo codes

Adds a table of promo codes, and which one an order used.

Revision ID: 0039_promo_codes
Revises: 0038_order_placing
Create Date: 2026-12-29
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0039_promo_codes"
down_revision: Union[str, None] = "0038_order_placing"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "promo_codes",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("code", sa.String(length=40), nullable=False, unique=True),
        sa.Column("discount_percentage", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    # SQLite can't add a foreign key to a table, so this rebuilds the table there.
    with op.batch_alter_table("gift_orders") as gift_orders:
        gift_orders.add_column(sa.Column("promo_code_id", sa.Integer(), nullable=True))
        gift_orders.create_foreign_key(
            "fk_gift_orders_promo_code_id", "promo_codes", ["promo_code_id"], ["id"]
        )


def downgrade() -> None:
    with op.batch_alter_table("gift_orders") as gift_orders:
        gift_orders.drop_constraint("fk_gift_orders_promo_code_id", type_="foreignkey")
        gift_orders.drop_column("promo_code_id")
    op.drop_table("promo_codes")
