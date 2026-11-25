"""Company settings and policy defaults (SPEC 7) of the principal's company."""

from datetime import datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import Company


async def get_settings(conn: AsyncConnection) -> dict[str, Any]:
    """RLS limits `companies` to the current company: exactly one row."""
    row = (await conn.execute(select(Company))).mappings().one()
    return dict(row)


async def update_settings(
    conn: AsyncConnection, changes: dict[str, Any], now: datetime
) -> dict[str, Any]:
    if changes:
        await conn.execute(update(Company).values(**changes, updated_at=now))
    return await get_settings(conn)
