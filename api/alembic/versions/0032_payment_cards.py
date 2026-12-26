"""cards sellers give us, and the wording they agreed to

A card is set up in our own form and charged later, at fulfillment. Only the
brand, last 4 digits and Stripe's ids are stored.

Revision ID: 0032_payment_cards
Revises: 0031_drop_monthly_billing
Create Date: 2026-12-26
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0032_payment_cards"
down_revision: Union[str, None] = "0031_drop_monthly_billing"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _timestamp(name: str, **kwargs) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), **kwargs)


def upgrade() -> None:
    op.create_table(
        "payment_cards",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "owner_user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("setup_intent_id", sa.String(length=255), nullable=False),
        sa.Column("payment_method_id", sa.String(length=255), nullable=True),
        sa.Column("brand", sa.String(length=32), nullable=True),
        sa.Column("last4", sa.String(length=4), nullable=True),
        sa.Column("wallet", sa.String(length=32), nullable=True),
        sa.Column("saved", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("failed_attempts", sa.Integer(), nullable=False, server_default="0"),
        _timestamp("created_at", nullable=False, server_default=sa.func.now()),
        _timestamp("removed_at", nullable=True),
        _timestamp("deleted_at", nullable=True),
    )
    op.create_index("ix_payment_cards_owner_user_id", "payment_cards", ["owner_user_id"])
    op.create_index(
        "ix_payment_cards_setup_intent_id", "payment_cards", ["setup_intent_id"], unique=True
    )
    op.create_index("ix_payment_cards_payment_method_id", "payment_cards", ["payment_method_id"])

    op.create_table(
        "payment_agreements",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "owner_user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("amount_cents", sa.Integer(), nullable=True),
        sa.Column("currency", sa.String(length=3), nullable=True),
        sa.Column("card_brand", sa.String(length=32), nullable=True),
        sa.Column("card_last4", sa.String(length=4), nullable=True),
        _timestamp("agreed_at", nullable=False, server_default=sa.func.now()),
    )
    op.create_index(
        "ix_payment_agreements_owner_user_id", "payment_agreements", ["owner_user_id"]
    )


def downgrade() -> None:
    op.drop_table("payment_agreements")
    op.drop_table("payment_cards")
