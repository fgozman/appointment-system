"""Client tokens (BR-07): issued after a one-time code, sent as `X-Client-Token`; only the
SHA-256 hash is stored. Tenant table with the usual RLS policy (SPEC 11.4).

Revision ID: 0007
Revises: 0006
Create Date: 2026-03-02
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_COMPANY = "NULLIF(current_setting('app.company_id', true), '')::uuid"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE client_tokens (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          company_id uuid NOT NULL REFERENCES companies (id),
          client_id uuid NOT NULL,
          verification_id uuid,
          token_hash bytea NOT NULL UNIQUE,
          expires_at timestamptz NOT NULL,
          created_at timestamptz NOT NULL DEFAULT now(),
          FOREIGN KEY (company_id, client_id)
            REFERENCES clients (company_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute("CREATE INDEX client_tokens_expiry ON client_tokens (expires_at)")
    op.execute("ALTER TABLE client_tokens ENABLE ROW LEVEL SECURITY")
    own = f"company_id = {CURRENT_COMPANY}"
    op.execute(
        f"CREATE POLICY tenant_isolation ON client_tokens FOR ALL TO app_api "
        f"USING ({own}) WITH CHECK ({own})"
    )
    op.execute("GRANT SELECT, INSERT, DELETE ON client_tokens TO app_api")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON client_tokens TO app_jobs")


def downgrade() -> None:
    op.execute("DROP TABLE client_tokens")
