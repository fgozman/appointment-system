"""Waitlist (Phase 7): offers name their slot; offers without a hold.

Every offer records the slot it offers (`resource_id`, `period`). With the policy's
`waitlist_first` off, offers go out without a hold, so `hold_id` becomes nullable; an
accept then books the slot only if it is still free. Indexes serve matching (waiting
entries of a service) and the entry-expiry and slot lookups of the worker.

Revision ID: 0011
Revises: 0010
Create Date: 2026-03-05
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE waitlist_offers
          ADD COLUMN resource_id uuid,
          ADD COLUMN period tstzrange,
          ALTER COLUMN hold_id DROP NOT NULL
        """
    )
    op.execute(
        """
        UPDATE waitlist_offers o SET resource_id = a.resource_id, period = a.period
        FROM appointments a WHERE a.id = o.hold_id
        """
    )
    op.execute(
        """
        ALTER TABLE waitlist_offers
          ALTER COLUMN resource_id SET NOT NULL,
          ALTER COLUMN period SET NOT NULL,
          ADD CONSTRAINT waitlist_offers_resource
            FOREIGN KEY (company_id, resource_id) REFERENCES resources (company_id, id),
          ADD CONSTRAINT waitlist_offers_period CHECK (NOT isempty(period))
        """
    )
    op.execute("CREATE INDEX waitlist_offers_entry ON waitlist_offers (entry_id)")
    op.execute("CREATE INDEX waitlist_offers_hold ON waitlist_offers (hold_id)")
    op.execute(
        "CREATE INDEX waitlist_offers_slot ON waitlist_offers (resource_id, lower(period))"
    )
    op.execute(
        """
        CREATE INDEX waitlist_entries_active_expiry ON waitlist_entries (expires_at)
          WHERE status IN ('waiting', 'offered')
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX waitlist_entries_active_expiry")
    op.execute("DROP INDEX waitlist_offers_slot")
    op.execute("DROP INDEX waitlist_offers_hold")
    op.execute("DROP INDEX waitlist_offers_entry")
    op.execute("DELETE FROM waitlist_offers WHERE hold_id IS NULL")
    op.execute(
        """
        ALTER TABLE waitlist_offers
          DROP CONSTRAINT waitlist_offers_period,
          DROP CONSTRAINT waitlist_offers_resource,
          DROP COLUMN period,
          DROP COLUMN resource_id,
          ALTER COLUMN hold_id SET NOT NULL
        """
    )
