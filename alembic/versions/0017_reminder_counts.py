"""`reminder_counts`: reminder rows per appointment, ids and counts only, for `app_readonly`
(the smoke suite, T-D-11, checks that a booking created its reminders; DEPLOYMENT.md 7.2:
app_readonly reads non-personal views only). Owned by the migration owner, so it counts
across companies without a tenant context; it exposes no client data.

Revision ID: 0017
Revises: 0016
Create Date: 2026-11-28
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE VIEW reminder_counts AS
        SELECT appointment_id,
               company_id,
               count(*) AS reminders,
               count(*) FILTER (WHERE status = 'pending') AS pending,
               count(*) FILTER (WHERE status = 'sent') AS sent,
               count(*) FILTER (WHERE status = 'cancelled') AS cancelled,
               count(*) FILTER (WHERE status = 'failed') AS failed
        FROM reminders
        GROUP BY appointment_id, company_id
        """
    )
    op.execute("GRANT SELECT ON reminder_counts TO app_readonly")


def downgrade() -> None:
    op.execute("DROP VIEW reminder_counts")
