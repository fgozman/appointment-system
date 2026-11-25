"""Client lookup for booking (Flow A step 1: find or create the client by phone/email)."""

import uuid
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import Client
from appointments.domain.clients import ClientContact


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
