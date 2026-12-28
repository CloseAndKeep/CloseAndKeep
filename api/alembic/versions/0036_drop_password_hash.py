"""drop password_hash

People log in with an emailed code or link, Google, or Microsoft. Nothing reads passwords any more.
Deploy only after the version that stopped reading this column is live.

Revision ID: 0036_drop_password_hash
Revises: 0035_microsoft_sign_in
Create Date: 2026-12-24
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0036_drop_password_hash"
down_revision: Union[str, None] = "0035_microsoft_sign_in"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_column("users", "password_hash")


def downgrade() -> None:
    # Deleted passwords cannot be restored. The column comes back empty.
    op.add_column("users", sa.Column("password_hash", sa.String(length=255), nullable=True))
