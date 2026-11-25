"""Catalogue use cases beyond plain CRUD (SPEC 10.2 Admin, BR-18).

Queries never filter by company themselves: row-level security on `app.company_id`
(set from the principal) is what limits them to one tenant.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import (
    Company,
    Resource,
    ScheduleBlock,
    Service,
    ServiceCategory,
    ServiceResource,
)
from appointments.errors import AppError
from appointments.services import crud

SCHEDULE_CONSTRAINTS = {
    "schedule_blocks_no_overlap": AppError(
        409, "schedule_overlap", "the resource already has a block at that time"
    ),
    "schedule_blocks_location_conflict": AppError(
        409, "location_conflict", "another resource uses the location at that time"
    ),
}


async def get_service(conn: AsyncConnection, service_id: uuid.UUID) -> dict[str, Any] | None:
    row = (await conn.execute(select(Service).where(Service.id == service_id))).mappings()
    found = row.one_or_none()
    return None if found is None else dict(found)


async def location_mode(conn: AsyncConnection) -> str:
    mode: str = (await conn.execute(select(Company.location_mode))).scalar_one()
    return mode


async def create_service_category(
    conn: AsyncConnection, company_id: uuid.UUID, name: str, sort_order: int, now: datetime
) -> dict[str, Any]:
    values = {
        "company_id": company_id,
        "name": name,
        "sort_order": sort_order,
        "created_at": now,
        "updated_at": now,
    }
    return await crud.create(conn, ServiceCategory, values)


async def delete_service_category(conn: AsyncConnection, category_id: uuid.UUID) -> None:
    """Services in the category stay, uncategorised."""
    await crud.get(conn, ServiceCategory, category_id)
    await conn.execute(
        update(Service).where(Service.category_id == category_id).values(category_id=None)
    )
    await crud.remove(conn, ServiceCategory, category_id)


async def resources_of_service(
    conn: AsyncConnection, service_id: uuid.UUID
) -> list[dict[str, Any]]:
    query = (
        select(Resource.__table__)
        .join(ServiceResource, ServiceResource.resource_id == Resource.id)
        .where(ServiceResource.service_id == service_id)
        .order_by(Resource.name, Resource.id)
    )
    return [dict(r) for r in (await conn.execute(query)).mappings()]


async def set_service_resources(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    service_id: uuid.UUID,
    resource_ids: list[uuid.UUID],
) -> None:
    async with crud.translated(conn):
        await conn.execute(delete(ServiceResource).where(ServiceResource.service_id == service_id))
        if resource_ids:
            await conn.execute(
                insert(ServiceResource),
                [
                    {"company_id": company_id, "service_id": service_id, "resource_id": r}
                    for r in resource_ids
                ],
            )


async def update_resource(
    conn: AsyncConnection,
    resource_id: uuid.UUID,
    current: dict[str, Any],
    values: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    """BR-18 `fixed` mode: blocks follow the resource's default location."""
    row = await crud.change(conn, Resource, resource_id, values | {"updated_at": now})
    moved = values["default_location_id"] != current["default_location_id"]
    if moved and await location_mode(conn) == "fixed":
        async with crud.translated(conn, SCHEDULE_CONSTRAINTS):
            await conn.execute(
                update(ScheduleBlock)
                .where(ScheduleBlock.resource_id == resource_id)
                .values(location_id=values["default_location_id"])
            )
    return row
