"""Schedule blocks and stay rules may not overlap (SPEC 11.3, BR-17, BR-18)."""

import uuid
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from tests.integration import factories
from tests.integration.conftest import Tenant

EXCLUSION_VIOLATION = "23P01"


async def _block(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    resource_id: uuid.UUID,
    minutes: str,
    valid: str = "[2026-01-01,2026-07-01)",
    weekday: int = 1,
    location_id: uuid.UUID | None = None,
) -> None:
    await conn.execute(
        text(
            "INSERT INTO schedule_blocks (company_id, resource_id, weekday, minutes, valid, "
            "location_id) VALUES (:c, :r, :w, CAST(CAST(:m AS text) AS int4range), "
            "CAST(CAST(:v AS text) AS daterange), :l)"
        ),
        {
            "c": company_id,
            "r": resource_id,
            "w": weekday,
            "m": minutes,
            "v": valid,
            "l": location_id,
        },
    )


async def _stay_rule(
    conn: AsyncConnection, company_id: uuid.UUID, room_type: str, dates: str
) -> None:
    await conn.execute(
        text(
            "INSERT INTO stay_rules (company_id, room_type, dates, min_nights) "
            "VALUES (:c, :t, CAST(CAST(:d AS text) AS daterange), 2)"
        ),
        {"c": company_id, "t": room_type, "d": dates},
    )


async def _rejected(conn: AsyncConnection, coro: Any, state: str = EXCLUSION_VIOLATION) -> None:
    with pytest.raises(DBAPIError) as caught:
        async with conn.begin_nested():
            await coro
    assert factories.sqlstate(caught.value) == state, caught.value


async def test_T_P1_08_overlapping_blocks_for_one_resource_rejected(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    c, r = tenant.company_id, tenant.resource_id
    await _block(db_connection, c, r, "[540,720)")  # Monday 09:00-12:00
    await _rejected(db_connection, _block(db_connection, c, r, "[690,780)"))
    # Adjacent, another weekday, or disjoint validity: all fine.
    await _block(db_connection, c, r, "[720,960)")
    await _block(db_connection, c, r, "[540,720)", weekday=2)
    await _block(db_connection, c, r, "[540,720)", valid="[2026-07-01,2026-12-31)")


async def test_T_P1_08_two_resources_in_one_location_at_once_rejected(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    c = tenant.company_id
    cabinet = await factories.create_location(db_connection, c)
    other = await factories.create_resource(db_connection, c, name="Dr. Ionescu")
    await _block(db_connection, c, tenant.resource_id, "[540,720)", location_id=cabinet)
    await _rejected(
        db_connection, _block(db_connection, c, other, "[600,660)", location_id=cabinet)
    )
    await _block(db_connection, c, other, "[720,900)", location_id=cabinet)
    # Without a location there is nothing to clash on.
    await _block(db_connection, c, other, "[540,720)")


async def test_T_P1_08_block_minutes_must_lie_within_a_day(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    c, r = tenant.company_id, tenant.resource_id
    await _rejected(db_connection, _block(db_connection, c, r, "[1380,1500)"), "23514")
    await _rejected(db_connection, _block(db_connection, c, r, "[540,720)", weekday=8), "23514")


async def test_T_P1_09_overlapping_stay_rules_for_one_room_type_rejected(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    c = tenant.company_id
    await _stay_rule(db_connection, c, "double", "[2026-07-01,2026-09-01)")
    await _rejected(
        db_connection, _stay_rule(db_connection, c, "double", "[2026-08-15,2026-08-20)")
    )
    await _stay_rule(db_connection, c, "double", "[2026-09-01,2026-10-01)")
    await _stay_rule(db_connection, c, "single", "[2026-07-01,2026-09-01)")
    other_company = await factories.create_company(db_connection)
    await _stay_rule(db_connection, other_company, "double", "[2026-07-01,2026-09-01)")
