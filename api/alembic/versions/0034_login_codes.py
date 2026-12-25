"""6-digit code in the login email

The columns can be empty because the previous version keeps adding rows without
them while this deploys. Those rows still work as links.

Revision ID: 0034_login_codes
Revises: 0033_end_guest_sessions
Create Date: 2026-12-24
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0034_login_codes"
down_revision: Union[str, None] = "0033_end_guest_sessions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("magic_links", sa.Column("request_hash", sa.String(length=64), nullable=True))
    op.add_column("magic_links", sa.Column("code_hash", sa.String(length=128), nullable=True))
    op.add_column(
        "magic_links",
        sa.Column("code_attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("ix_magic_links_request_hash", "magic_links", ["request_hash"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_magic_links_request_hash", table_name="magic_links")
    op.drop_column("magic_links", "code_attempts")
    op.drop_column("magic_links", "code_hash")
    op.drop_column("magic_links", "request_hash")
