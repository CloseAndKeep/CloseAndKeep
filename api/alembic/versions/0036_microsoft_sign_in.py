"""Sign in with Microsoft: users.microsoft_sub, and the login waiting for a code

Revision ID: 0036_microsoft_sign_in
Revises: 0035_drop_password_hash
Create Date: 2026-12-27
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0036_microsoft_sign_in"
down_revision: Union[str, None] = "0035_drop_password_hash"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("microsoft_sub", sa.String(length=255), nullable=True))
    op.create_index("ix_users_microsoft_sub", "users", ["microsoft_sub"], unique=True)
    op.add_column("magic_links", sa.Column("microsoft_sub", sa.String(length=255), nullable=True))


def downgrade() -> None:
    # The older version would accept a waiting Microsoft login as a normal one.
    op.execute(sa.text("DELETE FROM magic_links WHERE microsoft_sub IS NOT NULL"))
    op.drop_column("magic_links", "microsoft_sub")
    op.drop_index("ix_users_microsoft_sub", table_name="users")
    op.drop_column("users", "microsoft_sub")
