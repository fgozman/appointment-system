"""`auth_api_key` also returns `last_used_at`, so the API updates it at most once a minute
without a write on every request (SPEC 10.4 API keys).

Revision ID: 0006
Revises: 0005
Create Date: 2025-11-25
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SAFE = "SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp"


def _create(with_last_used: bool) -> None:
    extra_col = ", last_used_at timestamptz" if with_last_used else ""
    extra_sel = ", k.last_used_at" if with_last_used else ""
    op.execute(
        f"""
        CREATE FUNCTION auth_api_key(p_key_id text)
        RETURNS TABLE (
          api_key_id uuid, company_id uuid, key_hash bytea, kind api_key_kind, scopes text[],
          allowed_origins text[], expires_at timestamptz, revoked_at timestamptz,
          company_status company_status{extra_col}
        )
        LANGUAGE sql STABLE {SAFE} AS $$
          SELECT k.id, k.company_id, k.key_hash, k.kind, k.scopes, k.allowed_origins,
                 k.expires_at, k.revoked_at, c.status{extra_sel}
            FROM api_keys k JOIN companies c ON c.id = k.company_id
           WHERE k.key_id = p_key_id
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION auth_api_key(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION auth_api_key(text) TO app_api")


def upgrade() -> None:
    op.execute("DROP FUNCTION auth_api_key(text)")
    _create(with_last_used=True)


def downgrade() -> None:
    op.execute("DROP FUNCTION auth_api_key(text)")
    _create(with_last_used=False)
