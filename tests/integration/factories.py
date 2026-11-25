"""Raw-SQL test data builders. They run as the connection's current role."""

import itertools
import json
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_counter = itertools.count(1)


def next_reference_code() -> str:
    """Unique per test session, valid against `^APT-[2-9A-HJ-NP-Z]{6}$`."""
    n = next(_counter)
    chars = []
    for _ in range(6):
        n, i = divmod(n, len(CODE_ALPHABET))
        chars.append(CODE_ALPHABET[i])
    return "APT-" + "".join(reversed(chars))


def sqlstate(error: DBAPIError) -> str | None:
    code: str | None = getattr(error.orig, "sqlstate", None)
    return code


async def _insert(conn: AsyncConnection, table: str, values: dict[str, Any]) -> uuid.UUID:
    columns = ", ".join(values)
    params = ", ".join(f":{k}" for k in values)
    row_id = await conn.scalar(
        text(f"INSERT INTO {table} ({columns}) VALUES ({params}) RETURNING id"), values
    )
    assert isinstance(row_id, uuid.UUID)
    return row_id


async def create_company(conn: AsyncConnection, **values: Any) -> uuid.UUID:
    slug = values.pop("slug", f"co-{uuid.uuid4().hex[:10]}")
    return await _insert(
        conn,
        "companies",
        {"name": slug.title(), "slug": slug, "default_language": "ro", **values},
    )


async def create_location(conn: AsyncConnection, company_id: uuid.UUID) -> uuid.UUID:
    return await _insert(conn, "locations", {"company_id": company_id, "name": "Cabinet 1"})


async def create_resource(
    conn: AsyncConnection, company_id: uuid.UUID, capacity: int = 1, **values: Any
) -> uuid.UUID:
    return await _insert(
        conn,
        "resources",
        {
            "company_id": company_id,
            "kind": "person",
            "name": "Dr. Popescu",
            "capacity": capacity,
            **values,
        },
    )


async def create_service(conn: AsyncConnection, company_id: uuid.UUID, **values: Any) -> uuid.UUID:
    return await _insert(
        conn,
        "services",
        {
            "company_id": company_id,
            "name": "ORL consultation",
            "slot_type": "interval",
            "duration_minutes": 30,
            **values,
        },
    )


async def create_client(conn: AsyncConnection, company_id: uuid.UUID, **values: Any) -> uuid.UUID:
    if "phone_e164" not in values and "email" not in values:
        values["phone_e164"] = f"+4072{uuid.uuid4().int % 10**7:07d}"
    return await _insert(conn, "clients", {"company_id": company_id, **values})


async def insert_appointment(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    service_id: uuid.UUID,
    resource_id: uuid.UUID,
    client_id: uuid.UUID | None,
    start: datetime,
    end: datetime,
    status: str = "booked",
    **values: Any,
) -> uuid.UUID:
    row = {
        "company_id": company_id,
        "service_id": service_id,
        "resource_id": resource_id,
        "client_id": client_id,
        "reference_code": values.pop("reference_code", next_reference_code()),
        "status": status,
        "created_via": "api",
        **values,
    }
    if "booking_data" in row:
        row["booking_data"] = json.dumps(row["booking_data"])
    columns = ", ".join(row)
    params = ", ".join(f"CAST(:{k} AS jsonb)" if k == "booking_data" else f":{k}" for k in row)
    row_id = await conn.scalar(
        text(
            f"INSERT INTO appointments ({columns}, period) "
            f"VALUES ({params}, tstzrange(:_start, :_end, '[)')) RETURNING id"
        ),
        {**row, "_start": start, "_end": end},
    )
    assert isinstance(row_id, uuid.UUID)
    return row_id
