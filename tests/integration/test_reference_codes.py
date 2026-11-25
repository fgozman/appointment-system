"""T-P1-12: reference codes are unique per company and regenerated on collision."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from appointments.db.models import Appointment
from appointments.db.repositories.appointments import (
    AppointmentRepository,
    ReferenceCodesExhaustedError,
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


@pytest.fixture
async def session(db_connection: AsyncConnection) -> AsyncIterator[AsyncSession]:
    async with AsyncSession(
        bind=db_connection, join_transaction_mode="create_savepoint", expire_on_commit=False
    ) as session:
        yield session


def _appointment(t: Tenant, hour: int) -> Appointment:
    start = T10 + timedelta(hours=hour)
    return Appointment(
        company_id=t.company_id,
        service_id=t.service_id,
        resource_id=t.resource_id,
        client_id=t.client_id,
        period=Range(start, start + timedelta(minutes=30), bounds="[)"),
        status="booked",
        created_via="api",
    )


async def test_T_P1_12_repository_assigns_valid_code(session: AsyncSession, tenant: Tenant) -> None:
    repo = AppointmentRepository(session, FakeRandomSource(seed=5))
    appointment = await repo.add(_appointment(tenant, 0))
    stored = await session.scalar(
        select(Appointment.reference_code).where(Appointment.id == appointment.id)
    )
    assert stored == appointment.reference_code
    assert stored is not None
    assert stored.startswith("APT-")


async def test_T_P1_12_code_regenerated_on_collision(session: AsyncSession, tenant: Tenant) -> None:
    first = await AppointmentRepository(session, ScriptedRandom("AAAAAA")).add(
        _appointment(tenant, 0)
    )
    assert first.reference_code == "APT-AAAAAA"

    repo = AppointmentRepository(session, ScriptedRandom("AAAAAA", "AAAAAA", "BBBBBB"))
    second = await repo.add(_appointment(tenant, 1))

    assert second.reference_code == "APT-BBBBBB"
    codes = (await session.scalars(select(Appointment.reference_code))).all()
    assert sorted(codes) == ["APT-AAAAAA", "APT-BBBBBB"]


async def test_T_P1_12_same_code_allowed_in_another_company(
    session: AsyncSession, db_connection: AsyncConnection, tenant: Tenant
) -> None:
    await AppointmentRepository(session, ScriptedRandom("CCCCCC")).add(_appointment(tenant, 0))
    other_company = await factories.create_company(db_connection)
    other = Tenant(
        company_id=other_company,
        service_id=await factories.create_service(db_connection, other_company),
        resource_id=await factories.create_resource(db_connection, other_company),
        client_id=await factories.create_client(db_connection, other_company),
    )
    added = await AppointmentRepository(session, ScriptedRandom("CCCCCC")).add(
        _appointment(other, 0)
    )
    assert added.reference_code == "APT-CCCCCC"


async def test_T_P1_12_gives_up_after_max_attempts(session: AsyncSession, tenant: Tenant) -> None:
    await AppointmentRepository(session, ScriptedRandom("DDDDDD")).add(_appointment(tenant, 0))
    repo = AppointmentRepository(session, ScriptedRandom(*["DDDDDD"] * 3), max_code_attempts=3)
    with pytest.raises(ReferenceCodesExhaustedError):
        await repo.add(_appointment(tenant, 1))


async def test_T_P1_12_other_integrity_errors_are_not_retried(
    session: AsyncSession, tenant: Tenant
) -> None:
    await AppointmentRepository(session, FakeRandomSource(seed=1)).add(_appointment(tenant, 0))
    # Same slot on a capacity-1 resource: exclusion violation, raised immediately.
    repo = AppointmentRepository(session, ScriptedRandom("EEEEEE"))
    with pytest.raises(DBAPIError) as caught:
        await repo.add(_appointment(tenant, 0))
    assert factories.sqlstate(caught.value) == "23P01"


async def test_T_P1_06_repository_expire_holds_uses_injected_now(
    session: AsyncSession, tenant: Tenant
) -> None:
    hold = _appointment(tenant, 0)
    hold.status = "held"
    hold.hold_purpose = "client"
    hold.hold_expires_at = T10
    repo = AppointmentRepository(session, FakeRandomSource(seed=2))
    await repo.add(hold)
    assert await repo.expire_holds(tenant.resource_id, now=T10 - timedelta(seconds=1)) == 0
    assert await repo.expire_holds(tenant.resource_id, now=T10) == 1
    await session.refresh(hold)
    assert hold.status == "expired"
