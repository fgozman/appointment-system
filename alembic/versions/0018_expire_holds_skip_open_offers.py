"""`expire_holds` leaves a waitlist hold with open offers alone, like the hold-expiry job:
the offer-timeout job decides whether the next entries get the slot (Flow D 6). Before,
a hold request in the gap between an offer's deadline and the next worker pass expired
the waitlist hold and took the slot, and the remaining entries never got their round.

Revision ID: 0018
Revises: 0017
Create Date: 2026-11-28
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FUNCTION = """
    CREATE OR REPLACE FUNCTION expire_holds(p_resource_id uuid, p_now timestamptz DEFAULT now())
    RETURNS integer LANGUAGE plpgsql AS $$
    DECLARE
      released integer;
    BEGIN
      UPDATE appointments a
         SET status = 'expired'
       WHERE a.status = 'held'
         AND a.hold_expires_at <= p_now
         AND (p_resource_id IS NULL OR a.resource_id = p_resource_id)
         {open_offers};
      GET DIAGNOSTICS released = ROW_COUNT;
      RETURN released;
    END
    $$
"""
_OPEN_OFFERS = """AND NOT EXISTS (
               SELECT 1 FROM waitlist_offers o WHERE o.hold_id = a.id AND o.status = 'open')"""


def upgrade() -> None:
    op.execute(_FUNCTION.format(open_offers=_OPEN_OFFERS))


def downgrade() -> None:
    op.execute(_FUNCTION.format(open_offers=""))
