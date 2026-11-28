"""`/ready` reads the migration version as `app_api` (DEPLOYMENT.md 10; found by T-P10-04:
deployed APIs connect as app_api, which could not read `alembic_version`, so readiness
always reported `database_unreachable`). Read-only; nobody but the owner changes it.

Revision ID: 0016
Revises: 0015
Create Date: 2026-11-28
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("GRANT SELECT ON alembic_version TO app_api")


def downgrade() -> None:
    op.execute("REVOKE SELECT ON alembic_version FROM app_api")
