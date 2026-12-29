"""drop the password and verify-email columns

People log in with an emailed code or link, Google, or Microsoft. Nothing reads these any more.
Deploy only after the version that stopped reading them is live.

Revision ID: 0037_drop_old_login_columns
Revises: 0036_pending_signups
Create Date: 2026-12-24
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0037_drop_old_login_columns"
down_revision: Union[str, None] = "0036_pending_signups"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index("ix_users_email_verification_token_hash", table_name="users")
    op.drop_column("users", "email_verification_token_hash")
    op.drop_column("users", "email_verification_expires_at")
    op.drop_column("users", "password_hash")
    op.drop_column("magic_links", "name")
    op.drop_column("magic_links", "company")


def downgrade() -> None:
    # Deleted passwords cannot be restored. The columns come back empty.
    op.add_column("magic_links", sa.Column("company", sa.String(length=255), nullable=True))
    op.add_column("magic_links", sa.Column("name", sa.String(length=255), nullable=True))
    op.add_column("users", sa.Column("password_hash", sa.String(length=255), nullable=True))
    op.add_column(
        "users",
        sa.Column("email_verification_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "users", sa.Column("email_verification_token_hash", sa.String(length=64), nullable=True)
    )
    op.create_index(
        "ix_users_email_verification_token_hash",
        "users",
        ["email_verification_token_hash"],
        unique=True,
    )
