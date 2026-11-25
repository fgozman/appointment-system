"""Catalogue reads and writes: categories, services, resources (SPEC 10.2 Admin).

Queries never filter by company themselves: row-level security on `app.company_id`
(set from the principal) is what limits them to one tenant.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import insert, select, tuple_
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import Resource, Service, ServiceCategory

SortKey = tuple[Any, ...] | None


async def list_resources(conn: AsyncConnection, limit: int, after: SortKey) -> list[dict[str, Any]]:
    query = select(Resource).order_by(Resource.name, Resource.id).limit(limit)
    if after is not None:
        query = query.where(tuple_(Resource.name, Resource.id) > tuple_(*after))
    return [dict(r) for r in (await conn.execute(query)).mappings()]


async def list_service_categories(
    conn: AsyncConnection, limit: int, after: SortKey
) -> list[dict[str, Any]]:
    order = (ServiceCategory.sort_order, ServiceCategory.id)
    query = select(ServiceCategory).order_by(*order).limit(limit)
    if after is not None:
        query = query.where(tuple_(*order) > tuple_(*after))
    return [dict(r) for r in (await conn.execute(query)).mappings()]


async def create_service_category(
    conn: AsyncConnection, company_id: uuid.UUID, name: str, sort_order: int, now: datetime
) -> dict[str, Any]:
    row = (
        await conn.execute(
            insert(ServiceCategory)
            .values(
                company_id=company_id,
                name=name,
                sort_order=sort_order,
                created_at=now,
                updated_at=now,
            )
            .returning(ServiceCategory)
        )
    ).mappings()
    return dict(row.one())


async def get_service(conn: AsyncConnection, service_id: uuid.UUID) -> dict[str, Any] | None:
    row = (await conn.execute(select(Service).where(Service.id == service_id))).mappings()
    found = row.one_or_none()
    return None if found is None else dict(found)
