"""privacy-safe address-link open and outcome analytics

Revision ID: 0030_address_link_analytics
Revises: 0029_mcp_oauth
Create Date: 2026-12-14
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0030_address_link_analytics"
down_revision: Union[str, None] = "0029_mcp_oauth"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "gift_orders",
        sa.Column(
            "address_requested",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "gift_orders",
        sa.Column(
            "address_link_open_count",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "gift_orders",
        sa.Column(
            "address_opens_via_link",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "gift_orders",
        sa.Column(
            "address_opens_via_redeem",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "gift_orders",
        sa.Column("address_link_first_opened_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "gift_orders",
        sa.Column("address_link_last_opened_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "gift_orders",
        sa.Column("address_submitted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "gift_orders",
        sa.Column("address_submitted_via", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "gift_orders",
        sa.Column("address_declined_at", sa.DateTime(timezone=True), nullable=True),
    )

    # Mark gifts that still show signs of a recipient address request.
    # Completed historical requests that already cleared token and code stay unmarked.
    op.execute(
        sa.text(
            """
            UPDATE gift_orders
            SET address_requested = true
            WHERE status = 'no_address'
               OR address_request_token IS NOT NULL
               OR redeem_code IS NOT NULL
               OR address_request_sent_at IS NOT NULL
               OR (
                    status = 'canceled'
                    AND (shipping_address IS NULL OR shipping_address = '')
                    AND recipient_email IS NOT NULL
                    AND recipient_email <> ''
               )
            """
        )
    )

    op.create_table(
        "address_link_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("owner_user_id", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=16), nullable=False),
        sa.Column("channel", sa.String(length=16), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["order_id"], ["gift_orders.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_address_link_events_order_id", "address_link_events", ["order_id"])
    op.create_index(
        "ix_address_link_events_owner_user_id", "address_link_events", ["owner_user_id"]
    )
    op.create_index(
        "ix_address_link_events_event_type", "address_link_events", ["event_type"]
    )
    op.create_index(
        "ix_address_link_events_created_at", "address_link_events", ["created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_address_link_events_created_at", table_name="address_link_events")
    op.drop_index("ix_address_link_events_event_type", table_name="address_link_events")
    op.drop_index("ix_address_link_events_owner_user_id", table_name="address_link_events")
    op.drop_index("ix_address_link_events_order_id", table_name="address_link_events")
    op.drop_table("address_link_events")
    op.drop_column("gift_orders", "address_declined_at")
    op.drop_column("gift_orders", "address_submitted_via")
    op.drop_column("gift_orders", "address_submitted_at")
    op.drop_column("gift_orders", "address_link_last_opened_at")
    op.drop_column("gift_orders", "address_link_first_opened_at")
    op.drop_column("gift_orders", "address_opens_via_redeem")
    op.drop_column("gift_orders", "address_opens_via_link")
    op.drop_column("gift_orders", "address_link_open_count")
    op.drop_column("gift_orders", "address_requested")
