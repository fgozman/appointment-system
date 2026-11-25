"""Database roles app_api, app_jobs, app_platform, app_readonly (DEPLOYMENT.md 7.2).

Roles are cluster-wide and created NOLOGIN; provisioning sets LOGIN and passwords
outside git. Downgrade revokes this database's privileges but keeps the roles, since
other databases in the cluster may use them.

Revision ID: 0002
Revises: 0001
Create Date: 2025-11-25
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLES = {
    "app_api": "NOLOGIN NOBYPASSRLS",
    "app_jobs": "NOLOGIN BYPASSRLS",
    "app_platform": "NOLOGIN NOBYPASSRLS",
    "app_readonly": "NOLOGIN NOBYPASSRLS",
}


def upgrade() -> None:
    for role, attributes in ROLES.items():
        op.execute(
            f"""
            DO $$
            BEGIN
              IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN
                CREATE ROLE {role} {attributes};
              END IF;
            END
            $$
            """
        )
    op.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    for role in ROLES:
        op.execute(f"GRANT USAGE ON SCHEMA public TO {role}")
        op.execute(
            f"DO $$ BEGIN EXECUTE format('GRANT CONNECT ON DATABASE %I TO {role}', "
            "current_database()); END $$"
        )


def downgrade() -> None:
    for role in ROLES:
        op.execute(
            f"DO $$ BEGIN EXECUTE format('REVOKE CONNECT ON DATABASE %I FROM {role}', "
            "current_database()); END $$"
        )
        op.execute(f"REVOKE USAGE ON SCHEMA public FROM {role}")
