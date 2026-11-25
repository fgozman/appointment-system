import uuid
from dataclasses import dataclass

import pytest
from sqlalchemy.ext.asyncio import AsyncConnection

from tests.integration import factories


@dataclass(frozen=True)
class Tenant:
    company_id: uuid.UUID
    service_id: uuid.UUID
    resource_id: uuid.UUID
    client_id: uuid.UUID


@pytest.fixture
async def tenant(db_connection: AsyncConnection) -> Tenant:
    """A company with one interval service, one capacity-1 resource and one client."""
    company_id = await factories.create_company(db_connection)
    return Tenant(
        company_id=company_id,
        service_id=await factories.create_service(db_connection, company_id),
        resource_id=await factories.create_resource(db_connection, company_id),
        client_id=await factories.create_client(db_connection, company_id),
    )
