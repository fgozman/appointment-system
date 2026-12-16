"""`sessions.turn_started_at`: the start of the turn in progress (SPEC 12.1). A message to a
session whose turn started less than `TURN_LEASE` ago is refused with 409 `session_busy`, so
two requests never run the graph on one session's thread at the same time.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-16
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE sessions ADD COLUMN turn_started_at timestamptz")


def downgrade() -> None:
    op.execute("ALTER TABLE sessions DROP COLUMN turn_started_at")
