import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from appointments.db.models import Client
from appointments.domain.clients import ClientContact


class ClientRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(
        self,
        company_id: uuid.UUID,
        contact: ClientContact,
        name: str | None = None,
        language: str | None = None,
    ) -> Client:
        """Insert a client; a duplicate phone or email raises and leaves the session usable."""
        client = Client(
            company_id=company_id,
            phone_e164=contact.phone_e164,
            email=contact.email,
            name=name,
            language=language,
        )
        async with self._session.begin_nested():
            self._session.add(client)
        return client

    async def find_by_phone(self, company_id: uuid.UUID, phone_e164: str) -> Client | None:
        return await self._session.scalar(
            select(Client).where(Client.company_id == company_id, Client.phone_e164 == phone_e164)
        )

    async def find_by_email(self, company_id: uuid.UUID, email: str) -> Client | None:
        return await self._session.scalar(
            select(Client).where(Client.company_id == company_id, Client.email == email)
        )
