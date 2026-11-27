"""Company settings and policy defaults (SPEC 7) of the principal's company."""

from datetime import datetime
from typing import Any

from sqlalchemy import Uuid, cast, func, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import Company

# The tenant context (`app.company_id`). RLS already limits `app_api` to this row, but the
# worker's `app_jobs` bypasses RLS, so the company is always named explicitly.
CURRENT_COMPANY = cast(func.nullif(func.current_setting("app.company_id", True), ""), Uuid)


async def get_settings(conn: AsyncConnection) -> dict[str, Any]:
    """The company of the current tenant context: exactly one row."""
    row = (await conn.execute(select(Company).where(Company.id == CURRENT_COMPANY))).mappings()
    return dict(row.one())


async def update_settings(
    conn: AsyncConnection, changes: dict[str, Any], now: datetime
) -> dict[str, Any]:
    if changes:
        await conn.execute(
            update(Company).where(Company.id == CURRENT_COMPANY).values(**changes, updated_at=now)
        )
    return await get_settings(conn)
