"""Sign in with Google: google_sub, accounts without a password, and login time

Revision ID: 0031_google_sign_in
Revises: 0030_address_link_analytics
Create Date: 2026-12-23
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0031_google_sign_in"
down_revision: Union[str, None] = "0030_address_link_analytics"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "sessions", sa.Column("authenticated_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("users", sa.Column("google_sub", sa.String(length=255), nullable=True))
    op.create_index("ix_users_google_sub", "users", ["google_sub"], unique=True)
    with op.batch_alter_table("users") as batch:
        batch.alter_column("password_hash", existing_type=sa.String(length=255), nullable=True)


def downgrade() -> None:
    # An empty hash never matches, so Google-only users cannot log in with a password.
    op.execute(sa.text("UPDATE users SET password_hash = '' WHERE password_hash IS NULL"))
    with op.batch_alter_table("users") as batch:
        batch.alter_column("password_hash", existing_type=sa.String(length=255), nullable=False)
    op.drop_index("ix_users_google_sub", table_name="users")
    op.drop_column("users", "google_sub")
    op.drop_column("sessions", "authenticated_at")
