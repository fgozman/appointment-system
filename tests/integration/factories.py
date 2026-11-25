"""Raw-SQL test data builders. They run as the connection's current role."""

import itertools
import json
import uuid
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.errors import sqlstate as sqlstate  # re-exported for tests
from appointments.domain.reference_codes import REFERENCE_CODE_ALPHABET

CODE_ALPHABET = REFERENCE_CODE_ALPHABET
_counter = itertools.count(1)


def next_reference_code() -> str:
    """Unique per test session, valid against `^APT-[2-9A-HJ-NP-Z]{6}$`."""
    n = next(_counter)
    chars = []
    for _ in range(6):
        n, i = divmod(n, len(CODE_ALPHABET))
        chars.append(CODE_ALPHABET[i])
    return "APT-" + "".join(reversed(chars))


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


async def create_company_user(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    roles: tuple[str, ...] = ("company_admin",),
    **values: Any,
) -> uuid.UUID:
    values.setdefault("idp_subject", str(uuid.uuid4()))
    values.setdefault("email", f"user-{uuid.uuid4().hex[:8]}@example.eu")
    values.setdefault("status", "active")
    return await _insert(
        conn, "company_users", {"company_id": company_id, "roles": list(roles), **values}
    )


async def create_api_key(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    created_by: uuid.UUID,
    key_id: str,
    key_hash: bytes,
    scopes: tuple[str, ...] = ("admin",),
    expires_at: datetime | None = None,
    **values: Any,
) -> uuid.UUID:
    return await _insert(
        conn,
        "api_keys",
        {
            "company_id": company_id,
            "name": values.pop("name", "Test key"),
            "kind": values.pop("kind", "secret"),
            "key_id": key_id,
            "key_hash": key_hash,
            "scopes": list(scopes),
            "expires_at": expires_at or datetime(2099, 1, 1, tzinfo=UTC),
            "created_by": created_by,
            **values,
        },
    )


async def link_service_resource(
    conn: AsyncConnection, company_id: uuid.UUID, service_id: uuid.UUID, resource_id: uuid.UUID
) -> None:
    await conn.execute(
        text(
            "INSERT INTO service_resources (company_id, service_id, resource_id) "
            "VALUES (:c, :s, :r)"
        ),
        {"c": company_id, "s": service_id, "r": resource_id},
    )


async def create_schedule_block(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    resource_id: uuid.UUID,
    weekday: int,
    start_minute: int,
    end_minute: int,
    valid_from: date,
    valid_to: date | None = None,
    location_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """`valid_to` is inclusive; None means open-ended."""
    row_id = await conn.scalar(
        text(
            "INSERT INTO schedule_blocks (company_id, resource_id, weekday, minutes, valid, "
            "location_id) VALUES (:c, :r, :w, int4range(:a, :b), daterange(:f, :t, '[]'), :l) "
            "RETURNING id"
        ),
        {
            "c": company_id,
            "r": resource_id,
            "w": weekday,
            "a": start_minute,
            "b": end_minute,
            "f": valid_from,
            "t": valid_to,
            "l": location_id,
        },
    )
    assert isinstance(row_id, uuid.UUID)
    return row_id


async def create_schedule_exception(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    kind: str,
    start: datetime,
    end: datetime,
    resource_id: uuid.UUID | None = None,
) -> uuid.UUID:
    row_id = await conn.scalar(
        text(
            "INSERT INTO schedule_exceptions (company_id, resource_id, kind, period) "
            "VALUES (:c, :r, :k, tstzrange(:s, :e, '[)')) RETURNING id"
        ),
        {"c": company_id, "r": resource_id, "k": kind, "s": start, "e": end},
    )
    assert isinstance(row_id, uuid.UUID)
    return row_id


async def create_stay_rule(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    room_type: str,
    date_from: date,
    date_to: date,
    **values: Any,
) -> uuid.UUID:
    """Arrival dates `date_from`..`date_to`, both inclusive."""
    extra = "".join(f", {k}" for k in values)
    params = "".join(f", :{k}" for k in values)
    row_id = await conn.scalar(
        text(
            f"INSERT INTO stay_rules (company_id, room_type, dates{extra}) "
            f"VALUES (:c, :rt, daterange(:f, :t, '[]'){params}) RETURNING id"
        ),
        {"c": company_id, "rt": room_type, "f": date_from, "t": date_to, **values},
    )
    assert isinstance(row_id, uuid.UUID)
    return row_id
