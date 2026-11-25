"""Shared setup for Booking API tests (SPEC 10.2 Booking, Phase 4).

The API clock is Monday 2 March 2026 09:00 UTC (11:00 in Europe/Bucharest). The desk
works Tuesdays 09:00-12:00 local; the service lasts 30 minutes and has a fee.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import text

from tests.api.conftest import ApiTenant
from tests.integration import factories

TZ = ZoneInfo("Europe/Bucharest")
TUESDAY = date(2026, 3, 3)
PHONE = "+40721234567"


def local(day: date, hh: int, mm: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hh, mm, tzinfo=TZ)


@dataclass
class Desk:
    tenant: ApiTenant
    service_id: uuid.UUID
    resource_id: uuid.UUID

    @property
    def conn(self) -> Any:
        return self.tenant.conn

    async def resource(self, name: str, **values: Any) -> uuid.UUID:
        company = self.tenant.company_id
        resource_id = await factories.create_resource(self.conn, company, name=name, **values)
        await factories.link_service_resource(self.conn, company, self.service_id, resource_id)
        await factories.create_schedule_block(
            self.conn, company, resource_id, 2, 9 * 60, 12 * 60, date(2026, 1, 1)
        )
        return resource_id

    async def set_service(self, **values: Any) -> None:
        assignments = ", ".join(f"{k} = :{k}" for k in values)
        await self.conn.execute(
            text(f"UPDATE services SET {assignments} WHERE id = :id"),
            {**values, "id": self.service_id},
        )

    async def booked(
        self,
        start: datetime,
        client_id: uuid.UUID | None = None,
        resource_id: uuid.UUID | None = None,
        status: str = "booked",
        **values: Any,
    ) -> uuid.UUID:
        company = self.tenant.company_id
        client_id = client_id or await factories.create_client(self.conn, company)
        return await factories.insert_appointment(
            self.conn,
            company,
            self.service_id,
            resource_id or self.resource_id,
            client_id,
            start,
            start + timedelta(minutes=30),
            status,
            **values,
        )

    async def row(self, appointment_id: uuid.UUID | str) -> Any:
        result = await self.conn.execute(
            text("SELECT * FROM appointments WHERE id = :id"), {"id": appointment_id}
        )
        return result.one()


async def make_desk(tenant: ApiTenant) -> Desk:
    service_id = await factories.create_service(
        tenant.conn, tenant.company_id, fee_amount=150, fee_currency="RON", fee_kind="price"
    )
    desk = Desk(tenant, service_id, uuid.uuid4())
    desk.resource_id = await desk.resource("Dr. Popescu")
    return desk


@pytest.fixture
async def desk(tenant_a: ApiTenant) -> Desk:
    return await make_desk(tenant_a)


def hold_body(desk: Desk, start: datetime, **values: Any) -> dict[str, Any]:
    return {
        "service_id": str(desk.service_id),
        "resource_id": str(desk.resource_id),
        "start": start.isoformat(),
        "client": {"phone": PHONE, "name": "Ana Pop"},
        **values,
    }


async def hold(
    api: httpx.AsyncClient,
    desk: Desk,
    start: datetime,
    headers: dict[str, str] | None = None,
    **values: Any,
) -> httpx.Response:
    return await api.post(
        "/v1/holds", json=hold_body(desk, start, **values), headers=headers or desk.tenant.headers()
    )


async def held(api: httpx.AsyncClient, desk: Desk, start: datetime, **values: Any) -> str:
    response = await hold(api, desk, start, **values)
    assert response.status_code == 201, response.text
    hold_id: str = response.json()["id"]
    return hold_id


async def commit(
    api: httpx.AsyncClient,
    desk: Desk,
    hold_id: str,
    headers: dict[str, str] | None = None,
    **values: Any,
) -> httpx.Response:
    body = {"hold_id": hold_id, "booking_data": {}, **values}
    return await api.post("/v1/appointments", json=body, headers=headers or desk.tenant.headers())


def utc(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)
