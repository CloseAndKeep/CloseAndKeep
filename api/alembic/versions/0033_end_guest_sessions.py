"""end guest sessions

Guest mode was removed, and nothing checks for the guest role any more. An open
guest session would otherwise turn into a full account. Guest users and their
orders are kept so the orders can still ship.

Revision ID: 0033_end_guest_sessions
Revises: 0032_magic_links
Create Date: 2026-12-24
"""

from typing import Sequence, Union

from alembic import op


revision: str = "0033_end_guest_sessions"
down_revision: Union[str, None] = "0032_magic_links"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "DELETE FROM sessions WHERE user_id IN (SELECT id FROM users WHERE role = 'guest')"
    )


def downgrade() -> None:
    # Ended sessions cannot be restored.
    pass
