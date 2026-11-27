"""Conversation (Phase 8): transcript order.

Messages of one turn share the turn's clock reading, so `messages.seq` (an identity
column) keeps the order they were written in; transcripts sort by `created_at, seq`.

Revision ID: 0012
Revises: 0011
Create Date: 2026-03-06
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE messages ADD COLUMN seq bigint GENERATED ALWAYS AS IDENTITY")
    op.execute("DROP INDEX messages_session")
    op.execute("CREATE INDEX messages_session ON messages (session_id, created_at, seq)")


def downgrade() -> None:
    op.execute("DROP INDEX messages_session")
    op.execute("ALTER TABLE messages DROP COLUMN seq")
    op.execute("CREATE INDEX messages_session ON messages (session_id, created_at)")
