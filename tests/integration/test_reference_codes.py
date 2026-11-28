"""T-P1-12: reference codes are unique per company and regenerated on collision
(`insert_appointment`, the insert every booking path uses)."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.repositories.appointments import (
    ReferenceCodesExhaustedError,
    insert_appointment,
)
from tests.fakes.random import FakeRandomSource
from tests.integration import factories
from tests.integration.conftest import Tenant

T10 = datetime(2026, 3, 2, 10, 0, tzinfo=UTC)


class ScriptedRandom(FakeRandomSource):
    """Returns the scripted 6-character strings from `choice`, in order."""

    def __init__(self, *drawn: str) -> None:
        super().__init__()
        self._drawn = list(drawn)

    def choice(self, alphabet: str, n: int) -> str:
        value = self._drawn.pop(0)
        assert len(value) == n
        assert set(value) <= set(alphabet)
        return value


def _appointment(t: Tenant, hour: int, **values: Any) -> dict[str, Any]:
    start = T10 + timedelta(hours=hour)
    return {
        "company_id": t.company_id,
        "service_id": t.service_id,
        "resource_id": t.resource_id,
        "client_id": t.client_id,
        "period": Range(start, start + timedelta(minutes=30), bounds="[)"),
        "status": "booked",
        "created_via": "api",
        **values,
    }


async def _codes(conn: AsyncConnection, company_id: uuid.UUID) -> list[str]:
    query = text("SELECT reference_code FROM appointments WHERE company_id = :c")
    return sorted(await conn.scalars(query, {"c": company_id}))


async def test_T_P1_12_insert_assigns_valid_code(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    row = await insert_appointment(db_connection, _appointment(tenant, 0), FakeRandomSource(5))
    assert row["reference_code"].startswith("APT-")
    assert await _codes(db_connection, tenant.company_id) == [row["reference_code"]]


async def test_T_P1_12_code_regenerated_on_collision(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    first = await insert_appointment(
        db_connection, _appointment(tenant, 0), ScriptedRandom("AAAAAA")
    )
    assert first["reference_code"] == "APT-AAAAAA"

    random = ScriptedRandom("AAAAAA", "AAAAAA", "BBBBBB")
    second = await insert_appointment(db_connection, _appointment(tenant, 1), random)

    assert second["reference_code"] == "APT-BBBBBB"
    assert await _codes(db_connection, tenant.company_id) == ["APT-AAAAAA", "APT-BBBBBB"]


async def test_T_P1_12_same_code_allowed_in_another_company(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    await insert_appointment(db_connection, _appointment(tenant, 0), ScriptedRandom("CCCCCC"))
    other_company = await factories.create_company(db_connection)
    other = Tenant(
        company_id=other_company,
        service_id=await factories.create_service(db_connection, other_company),
        resource_id=await factories.create_resource(db_connection, other_company),
        client_id=await factories.create_client(db_connection, other_company),
    )
    added = await insert_appointment(
        db_connection, _appointment(other, 0), ScriptedRandom("CCCCCC")
    )
    assert added["reference_code"] == "APT-CCCCCC"


async def test_T_P1_12_gives_up_after_max_attempts(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    await insert_appointment(db_connection, _appointment(tenant, 0), ScriptedRandom("DDDDDD"))
    random = ScriptedRandom(*["DDDDDD"] * 3)
    with pytest.raises(ReferenceCodesExhaustedError):
        await insert_appointment(
            db_connection, _appointment(tenant, 1), random, max_code_attempts=3
        )


async def test_T_P1_12_other_integrity_errors_are_not_retried(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    await insert_appointment(db_connection, _appointment(tenant, 0), FakeRandomSource(1))
    # Same slot on a capacity-1 resource: exclusion violation, raised immediately, and the
    # transaction stays usable (savepoint).
    with pytest.raises(DBAPIError) as caught:
        await insert_appointment(db_connection, _appointment(tenant, 0), ScriptedRandom("EEEEEE"))
    assert factories.sqlstate(caught.value) == "23P01"
    assert len(await _codes(db_connection, tenant.company_id)) == 1


async def test_T_P1_06_expire_holds_uses_injected_now(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    hold = await insert_appointment(
        db_connection,
        _appointment(tenant, 0, status="held", hold_purpose="client", hold_expires_at=T10),
        FakeRandomSource(2),
    )

    async def expire(now: datetime) -> int:
        released = await db_connection.scalar(select(func.expire_holds(tenant.resource_id, now)))
        assert isinstance(released, int)
        return released

    assert await expire(T10 - timedelta(seconds=1)) == 0
    assert await expire(T10) == 1
    status = await db_connection.scalar(
        text("SELECT status FROM appointments WHERE id = :i"), {"i": hold["id"]}
    )
    assert status == "expired"
