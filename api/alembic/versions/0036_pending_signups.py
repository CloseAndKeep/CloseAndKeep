"""sign-ups waiting for a name and company

Revision ID: 0036_pending_signups
Revises: 0035_microsoft_sign_in
Create Date: 2026-12-27
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0036_pending_signups"
down_revision: Union[str, None] = "0035_microsoft_sign_in"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "pending_signups",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("email_verified", sa.Boolean(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=True),
        sa.Column("google_sub", sa.String(length=255), nullable=True),
        sa.Column("microsoft_sub", sa.String(length=255), nullable=True),
        sa.Column("next_path", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_pending_signups_token_hash", "pending_signups", ["token_hash"], unique=True)
    op.create_index("ix_pending_signups_email", "pending_signups", ["email"])
    op.create_index("ix_pending_signups_expires_at", "pending_signups", ["expires_at"])


def downgrade() -> None:
    op.drop_table("pending_signups")
