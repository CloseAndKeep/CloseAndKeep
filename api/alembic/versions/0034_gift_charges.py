"""what happened when each gift was charged

Revision ID: 0034_gift_charges
Revises: 0033_order_review
Create Date: 2026-12-26
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0034_gift_charges"
down_revision: Union[str, None] = "0033_order_review"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("gift_orders") as batch:
        batch.add_column(sa.Column("ready_notified_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("charge_key", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("charging_since", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("charged_card", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("card_problem", sa.String(length=16), nullable=True))
        batch.add_column(sa.Column("card_problem_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(
            sa.Column("card_problem_emailed_at", sa.DateTime(timezone=True), nullable=True)
        )
    # Team emails still waiting to be retried keep being retried under their new name.
    op.execute(
        "UPDATE notify_dead_letters SET context = 'ready-to-fulfill' WHERE context = 'ops-new-order'"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE notify_dead_letters SET context = 'ops-new-order' WHERE context = 'ready-to-fulfill'"
    )
    op.execute("UPDATE gift_orders SET status = 'ready' WHERE status = 'needs_card'")
    op.execute("UPDATE gift_orders SET payment_status = 'pending' WHERE payment_status = 'charging'")
    with op.batch_alter_table("gift_orders") as batch:
        for column in (
            "card_problem_emailed_at",
            "card_problem_at",
            "card_problem",
            "charged_card",
            "paid_at",
            "charging_since",
            "charge_key",
            "ready_notified_at",
        ):
            batch.drop_column(column)
