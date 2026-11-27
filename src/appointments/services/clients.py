"""Client lookup for booking (Flow A step 1: find or create the client by phone/email)."""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import insert, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import Appointment, Client
from appointments.domain import no_shows as no_show_rules
from appointments.domain.clients import ClientContact
from appointments.domain.no_shows import Standing
from appointments.errors import not_found
from appointments.services import no_shows


async def find(conn: AsyncConnection, contact: ClientContact) -> dict[str, Any] | None:
    """By phone first, then by email (each is unique per company)."""
    for column, value in ((Client.phone_e164, contact.phone_e164), (Client.email, contact.email)):
        if value is None:
            continue
        row = (await conn.execute(select(Client).where(column == value))).mappings().first()
        if row is not None:
            return dict(row)
    return None


async def find_or_create(
    conn: AsyncConnection, company_id: uuid.UUID, contact: ClientContact, name: str | None
) -> dict[str, Any]:
    """A concurrent insert of the same contact loses the unique race and is looked up again."""
    found = await find(conn, contact)
    if found is not None:
        return found
    values = {
        "company_id": company_id,
        "phone_e164": contact.phone_e164,
        "email": contact.email,
        "name": name,
    }
    try:
        async with conn.begin_nested():
            result = await conn.execute(insert(Client).values(**values).returning(Client))
            return dict(result.mappings().one())
    except IntegrityError:
        found = await find(conn, contact)
        if found is None:
            raise
        return found


# --- Staff search (SPEC 10.2 Staff `GET /v1/clients`) ---------------------------------------


@dataclass(frozen=True)
class Search:
    phone: str | None = None
    email: str | None = None
    name: str | None = None  # case-insensitive substring
    restricted: bool | None = None  # limit_active or block in force (BR-15)


@dataclass(frozen=True)
class Found:
    client: dict[str, Any]
    standing: Standing


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


async def search(
    conn: AsyncConnection,
    filters: Search,
    policy: Mapping[str, Any],
    tz: ZoneInfo,
    now: datetime,
    limit: int,
    after: tuple[Any, ...] | None,
) -> list[Found]:
    """By `created_at`, then id; up to `limit` matches. Standing uses the company's
    default no-show policy. `restricted` is decided per client, so candidates are read in
    batches until enough match."""
    query = select(Client).order_by(Client.created_at, Client.id).limit(limit)
    if filters.phone is not None:
        query = query.where(Client.phone_e164 == filters.phone)
    if filters.email is not None:
        query = query.where(Client.email == filters.email)
    if filters.name is not None:
        query = query.where(Client.name.ilike(_like(filters.name), escape="\\"))
    if filters.restricted:
        marked = select(Appointment.id).where(
            Appointment.client_id == Client.id, Appointment.status.in_(("no_show", "cancelled"))
        )
        query = query.where(marked.exists())
    found: list[Found] = []
    while len(found) < limit:
        batch_query = (
            query
            if after is None
            else query.where(tuple_(Client.created_at, Client.id) > tuple_(*after))
        )
        batch = [dict(r) for r in (await conn.execute(batch_query)).mappings()]
        standings = await no_shows.evaluate(conn, batch, policy, tz, now)
        for client in batch:
            standing = standings[client["id"]]
            restricted = no_show_rules.restriction(standing) is not None
            if filters.restricted is None or filters.restricted == restricted:
                found.append(Found(client, standing))
        if len(batch) < limit:
            break
        after = (batch[-1]["created_at"], batch[-1]["id"])
    return found[:limit]


async def get_found(
    conn: AsyncConnection,
    client_id: uuid.UUID,
    policy: Mapping[str, Any],
    tz: ZoneInfo,
    now: datetime,
) -> Found:
    row = (await conn.execute(select(Client).where(Client.id == client_id))).mappings().first()
    if row is None:
        raise not_found()
    client = dict(row)
    return Found(client, await no_shows.standing_of(conn, client, policy, tz, now))
