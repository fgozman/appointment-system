"""Notification outbox (SPEC 9): a queued row carries the placeholder values, the remaining
fallback `[{channel, to}]`, the sensitive flag and when it may be sent; the worker sends it.

Revision ID: 0008
Revises: 0007
Create Date: 2026-03-02
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE notifications
          ADD COLUMN variables jsonb NOT NULL DEFAULT '{}',
          ADD COLUMN fallback jsonb NOT NULL DEFAULT '[]',
          ADD COLUMN sensitive boolean NOT NULL DEFAULT false,
          ADD COLUMN send_after timestamptz NOT NULL DEFAULT now()
        """
    )
    op.execute(
        "CREATE INDEX notifications_due ON notifications (send_after) "
        "WHERE status = 'queued'::notification_status"
    )


def downgrade() -> None:
    op.execute("DROP INDEX notifications_due")
    op.execute(
        "ALTER TABLE notifications DROP COLUMN variables, DROP COLUMN fallback, "
        "DROP COLUMN sensitive, DROP COLUMN send_after"
    )
