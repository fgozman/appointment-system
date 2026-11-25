"""Row-level security and role privileges (SPEC 11.4, DEPLOYMENT.md 7.2).

- `app_api`: DML on tenant tables, limited by RLS to `app.company_id`.
- `app_jobs`: DML everywhere, BYPASSRLS (sets `app.company_id` per job anyway).
- `app_platform`: only companies, company_users, security_events, across all companies.
- `app_readonly`: nothing yet (non-personal views arrive later).

Revision ID: 0004
Revises: 0003
Create Date: 2025-11-25
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_COMPANY = "NULLIF(current_setting('app.company_id', true), '')::uuid"

# Tenant tables with a plain `company_id = current company` policy for app_api.
TENANT_TABLES = (
    "company_users",
    "api_keys",
    "webhook_endpoints",
    "webhook_deliveries",
    "service_categories",
    "services",
    "locations",
    "resources",
    "service_resources",
    "schedule_blocks",
    "schedule_exceptions",
    "stay_rules",
    "clients",
    "client_consents",
    "client_verifications",
    "sessions",
    "messages",
    "appointments",
    "appointment_events",
    "reminders",
    "waitlist_entries",
    "waitlist_offers",
    "faq_entries",
    "message_templates",
    "notifications",
    "inbox_items",
)
ALL_TABLES = (*TENANT_TABLES, "companies", "security_events", "model_registry")
PLATFORM_TABLES = ("companies", "company_users", "security_events")
DML = "SELECT, INSERT, UPDATE, DELETE"

# app_api privileges that differ from full DML.
API_PRIVILEGES = {
    "companies": "SELECT, UPDATE",
    "security_events": "SELECT, INSERT",
    "appointment_events": "SELECT",  # written only by the SECURITY DEFINER trigger
    "client_consents": "SELECT, INSERT",  # append-only
}
PLATFORM_PRIVILEGES = {
    "companies": "SELECT, INSERT, UPDATE",
    "company_users": "SELECT, INSERT, UPDATE",
    "security_events": "SELECT, INSERT",
}


def upgrade() -> None:
    for table in ALL_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")

    own = f"company_id = {CURRENT_COMPANY}"
    for table in (*TENANT_TABLES, "security_events"):
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} FOR ALL TO app_api "
            f"USING ({own}) WITH CHECK ({own})"
        )
    op.execute(
        f"CREATE POLICY tenant_isolation ON companies FOR ALL TO app_api "
        f"USING (id = {CURRENT_COMPANY}) WITH CHECK (id = {CURRENT_COMPANY})"
    )
    op.execute(
        f"CREATE POLICY tenant_isolation ON model_registry FOR ALL TO app_api "
        f"USING ({own}) WITH CHECK ({own})"
    )
    op.execute(
        "CREATE POLICY global_models_readable ON model_registry FOR SELECT TO app_api "
        "USING (company_id IS NULL)"
    )
    for table in PLATFORM_TABLES:
        op.execute(
            f"CREATE POLICY platform_all ON {table} FOR ALL TO app_platform "
            "USING (true) WITH CHECK (true)"
        )

    for table in ALL_TABLES:
        op.execute(f"GRANT {API_PRIVILEGES.get(table, DML)} ON {table} TO app_api")
        op.execute(f"GRANT {DML} ON {table} TO app_jobs")
    for table, privileges in PLATFORM_PRIVILEGES.items():
        op.execute(f"GRANT {privileges} ON {table} TO app_platform")

    op.execute("REVOKE EXECUTE ON FUNCTION expire_holds(uuid, timestamptz) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION expire_holds(uuid, timestamptz) TO app_api, app_jobs")


def downgrade() -> None:
    op.execute("GRANT EXECUTE ON FUNCTION expire_holds(uuid, timestamptz) TO PUBLIC")
    op.execute(
        "REVOKE EXECUTE ON FUNCTION expire_holds(uuid, timestamptz) FROM app_api, app_jobs"
    )
    for table in ALL_TABLES:
        op.execute(f"REVOKE ALL ON {table} FROM app_api, app_jobs, app_platform")
    for table in PLATFORM_TABLES:
        op.execute(f"DROP POLICY platform_all ON {table}")
    op.execute("DROP POLICY global_models_readable ON model_registry")
    for table in ALL_TABLES:
        op.execute(f"DROP POLICY tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
