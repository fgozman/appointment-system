"""Staff API (Phase 6): payment details and excused no-shows on appointments.

`paid_currency` goes with `paid_amount` (both or neither); `payment_reference` is the
company's own reference for the payment (BR-14). `outcome_excused_at` marks a no-show
that staff reclassified (BR-15): it stays `no_show` (SPEC 5.2 keeps it final) but no longer
counts. An index on the start serves the agenda and appointment search.

Revision ID: 0010
Revises: 0009
Create Date: 2026-03-04
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE appointments
          ADD COLUMN paid_currency char(3),
          ADD COLUMN payment_reference text,
          ADD COLUMN outcome_excused_at timestamptz,
          ADD CONSTRAINT appointments_paid_amount_currency
            CHECK ((paid_amount IS NULL) = (paid_currency IS NULL)),
          ADD CONSTRAINT appointments_excused_only_no_show
            CHECK (outcome_excused_at IS NULL OR status = 'no_show')
        """
    )
    op.execute("CREATE INDEX appointments_start ON appointments (company_id, lower(period))")


def downgrade() -> None:
    op.execute("DROP INDEX appointments_start")
    op.execute(
        """
        ALTER TABLE appointments
          DROP CONSTRAINT appointments_excused_only_no_show,
          DROP CONSTRAINT appointments_paid_amount_currency,
          DROP COLUMN outcome_excused_at,
          DROP COLUMN payment_reference,
          DROP COLUMN paid_currency
        """
    )
