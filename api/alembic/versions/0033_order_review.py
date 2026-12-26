"""orders are drafts until the seller presses Place order on the review page

A gift starts as a draft inside an order (order_placements), whose token is the
review link. Placing it locks each gift's price and the card to charge later.

Revision ID: 0033_order_review
Revises: 0032_payment_cards
Create Date: 2026-12-26
"""
from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0033_order_review"
down_revision: Union[str, None] = "0032_payment_cards"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    placements = op.create_table(
        "order_placements",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("token", sa.String(length=64), nullable=False),
        sa.Column(
            "owner_user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column(
            "card_id",
            sa.Integer(),
            sa.ForeignKey("payment_cards.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("placed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_order_placements_token", "order_placements", ["token"], unique=True)
    op.create_index("ix_order_placements_owner_user_id", "order_placements", ["owner_user_id"])
    op.create_index("ix_order_placements_card_id", "order_placements", ["card_id"])

    with op.batch_alter_table("gift_orders") as batch:
        batch.add_column(sa.Column("placement_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("price_cents", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("currency", sa.String(length=3), nullable=True))
        batch.create_foreign_key(
            "fk_gift_orders_placement_id",
            "order_placements",
            ["placement_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch.create_index("ix_gift_orders_placement_id", ["placement_id"])
    with op.batch_alter_table("payment_agreements") as batch:
        batch.add_column(sa.Column("placement_id", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            "fk_payment_agreements_placement_id",
            "order_placements",
            ["placement_id"],
            ["id"],
            ondelete="SET NULL",
        )

    _turn_unpaid_orders_into_drafts(placements)


def _turn_unpaid_orders_into_drafts(placements: sa.Table) -> None:
    """Unpaid orders nobody was emailed about yet become drafts, each with a review link."""
    orders = sa.table(
        "gift_orders",
        sa.column("id", sa.Integer),
        sa.column("owner_user_id", sa.Integer),
        sa.column("placement_id", sa.Integer),
        sa.column("status", sa.String),
        sa.column("payment_status", sa.String),
        sa.column("address_request_token", sa.String),
        sa.column("address_request_expires_at", sa.DateTime(timezone=True)),
        sa.column("address_request_sent_at", sa.DateTime(timezone=True)),
        sa.column("redeem_code", sa.String),
    )
    connection = op.get_bind()
    now = datetime.now(UTC)
    unpaid = connection.execute(
        sa.select(orders.c.id, orders.c.owner_user_id).where(
            orders.c.payment_status == "pending",
            sa.or_(
                orders.c.status == "pending_payment",
                sa.and_(
                    orders.c.status == "no_address",
                    orders.c.address_request_sent_at.is_(None),
                ),
            ),
        )
    ).all()
    for order_id, owner_user_id in unpaid:
        placement_id = connection.execute(
            placements.insert().values(
                token=token_urlsafe(32),
                owner_user_id=owner_user_id,
                source="web",
                created_at=now,
                expires_at=now + timedelta(days=30),
            )
        ).inserted_primary_key[0]
        connection.execute(
            orders.update()
            .where(orders.c.id == order_id)
            .values(
                status="draft",
                placement_id=placement_id,
                address_request_token=None,
                address_request_expires_at=None,
                redeem_code=None,
            )
        )


def downgrade() -> None:
    op.execute("UPDATE gift_orders SET status = 'pending_payment' WHERE status IN ('draft', 'ready')")
    with op.batch_alter_table("payment_agreements") as batch:
        batch.drop_constraint("fk_payment_agreements_placement_id", type_="foreignkey")
        batch.drop_column("placement_id")
    with op.batch_alter_table("gift_orders") as batch:
        batch.drop_index("ix_gift_orders_placement_id")
        batch.drop_constraint("fk_gift_orders_placement_id", type_="foreignkey")
        batch.drop_column("currency")
        batch.drop_column("price_cents")
        batch.drop_column("placement_id")
    op.drop_table("order_placements")
