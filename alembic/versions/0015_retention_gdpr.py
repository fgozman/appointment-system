"""Retention and GDPR (Phase 9, SPEC 14):

- `appointments.anonymised_at`: an appointment past its retention, or of an erased client,
  keeps its history without the client link; the client check allows a missing client only
  for waitlist-offer holds or anonymised appointments.
- `companies.retention_run_on`: the company-local day the nightly retention job last ran.
- `client_erasures`: one row per erased client (tenant table, RLS) so a repeated erasure
  answers the same result; `app_api` may only read and insert.

Downgrading fails while anonymised appointments without a client exist (the old check
would not hold); the erasure records are dropped.

Revision ID: 0015
Revises: 0014
Create Date: 2026-03-09
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_COMPANY = "NULLIF(current_setting('app.company_id', true), '')::uuid"
CLIENT_CHECK = """
  client_id IS NOT NULL
  OR (hold_purpose = 'waitlist_offer' AND status IN ('held', 'expired'))"""


def upgrade() -> None:
    op.execute("ALTER TABLE appointments ADD COLUMN anonymised_at timestamptz")
    op.execute("ALTER TABLE appointments DROP CONSTRAINT appointments_client_required")
    op.execute(
        "ALTER TABLE appointments ADD CONSTRAINT appointments_client_required "
        f"CHECK ({CLIENT_CHECK} OR anonymised_at IS NOT NULL)"
    )
    op.execute("ALTER TABLE companies ADD COLUMN retention_run_on date")
    op.execute(
        """
        CREATE TABLE client_erasures (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          company_id uuid NOT NULL REFERENCES companies (id),
          client_id uuid NOT NULL,
          erased_at timestamptz NOT NULL,
          actor_type text NOT NULL,
          actor_id text,
          result jsonb NOT NULL,
          UNIQUE (company_id, client_id)
        )
        """
    )
    op.execute("ALTER TABLE client_erasures ENABLE ROW LEVEL SECURITY")
    own = f"company_id = {CURRENT_COMPANY}"
    op.execute(
        f"CREATE POLICY tenant_isolation ON client_erasures FOR ALL TO app_api "
        f"USING ({own}) WITH CHECK ({own})"
    )
    op.execute("GRANT SELECT, INSERT ON client_erasures TO app_api")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON client_erasures TO app_jobs")
    op.execute(
        "CREATE INDEX appointments_retention ON appointments (company_id, upper(period)) "
        "WHERE anonymised_at IS NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX appointments_retention")
    op.execute("DROP TABLE client_erasures")
    op.execute("ALTER TABLE companies DROP COLUMN retention_run_on")
    op.execute("ALTER TABLE appointments DROP CONSTRAINT appointments_client_required")
    op.execute(
        f"ALTER TABLE appointments ADD CONSTRAINT appointments_client_required CHECK ({CLIENT_CHECK})"
    )
    op.execute("ALTER TABLE appointments DROP COLUMN anonymised_at")
