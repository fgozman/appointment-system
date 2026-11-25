"""Auth lookups before tenant context, and stored idempotent responses (SPEC 10.1, 11.4).

- `auth_company_by_organization`, `auth_company_user`, `auth_api_key`: SECURITY DEFINER
  functions so `app_api` can resolve a credential to its company while RLS still hides
  every tenant row (no `app.company_id` is set yet). Executable only by `app_api`.
- `idempotency_keys`: responses of creating POSTs, unique per company and key, under RLS.

Revision ID: 0005
Revises: 0004
Create Date: 2025-11-25
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_COMPANY = "NULLIF(current_setting('app.company_id', true), '')::uuid"
SAFE = "SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp"

FUNCTIONS = {
    "auth_company_by_organization(text)": f"""
        CREATE FUNCTION auth_company_by_organization(p_organization_id text)
        RETURNS TABLE (company_id uuid, status company_status)
        LANGUAGE sql STABLE {SAFE} AS $$
          SELECT c.id, c.status FROM companies c WHERE c.idp_organization_id = p_organization_id
        $$
    """,
    # The first valid token of an invited user marks them active; every lookup records
    # last_seen_at (callers cache the result for at most 60 s). Disabled users are untouched.
    "auth_company_user(uuid, text, timestamptz)": f"""
        CREATE FUNCTION auth_company_user(
          p_company_id uuid, p_idp_subject text, p_seen_at timestamptz
        )
        RETURNS TABLE (user_id uuid, status company_user_status, roles text[])
        LANGUAGE sql VOLATILE {SAFE} AS $$
          UPDATE company_users u
             SET status = CASE WHEN u.status = 'invited' THEN 'active' ELSE u.status END,
                 last_seen_at = CASE WHEN u.status = 'disabled' THEN u.last_seen_at
                                     ELSE p_seen_at END
           WHERE u.company_id = p_company_id AND u.idp_subject = p_idp_subject
          RETURNING u.id, u.status, u.roles
        $$
    """,
    "auth_api_key(text)": f"""
        CREATE FUNCTION auth_api_key(p_key_id text)
        RETURNS TABLE (
          api_key_id uuid, company_id uuid, key_hash bytea, kind api_key_kind, scopes text[],
          allowed_origins text[], expires_at timestamptz, revoked_at timestamptz,
          company_status company_status
        )
        LANGUAGE sql STABLE {SAFE} AS $$
          SELECT k.id, k.company_id, k.key_hash, k.kind, k.scopes, k.allowed_origins,
                 k.expires_at, k.revoked_at, c.status
            FROM api_keys k JOIN companies c ON c.id = k.company_id
           WHERE k.key_id = p_key_id
        $$
    """,
}


def upgrade() -> None:
    for signature, body in FUNCTIONS.items():
        op.execute(body)
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO app_api")

    op.execute(
        """
        CREATE TABLE idempotency_keys (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          company_id uuid NOT NULL REFERENCES companies (id),
          key uuid NOT NULL,
          method text NOT NULL,
          path text NOT NULL,
          request_hash bytea NOT NULL CHECK (octet_length(request_hash) = 32),
          response_status int NOT NULL CHECK (response_status BETWEEN 100 AND 599),
          response_body jsonb NOT NULL,
          created_at timestamptz NOT NULL,
          UNIQUE (company_id, key)
        )
        """
    )
    op.execute("CREATE INDEX idempotency_keys_created_at ON idempotency_keys (created_at)")
    op.execute("ALTER TABLE idempotency_keys ENABLE ROW LEVEL SECURITY")
    own = f"company_id = {CURRENT_COMPANY}"
    op.execute(
        f"CREATE POLICY tenant_isolation ON idempotency_keys FOR ALL TO app_api "
        f"USING ({own}) WITH CHECK ({own})"
    )
    op.execute("GRANT SELECT, INSERT, DELETE ON idempotency_keys TO app_api")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON idempotency_keys TO app_jobs")


def downgrade() -> None:
    op.execute("DROP TABLE idempotency_keys")
    for signature in FUNCTIONS:
        op.execute(f"DROP FUNCTION {signature}")
