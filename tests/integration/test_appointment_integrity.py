"""Booking integrity enforced by the database (SPEC 11.3, BR-02, BR-04)."""

import uuid
from collections.abc import Awaitable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from tests.integration import factories
from tests.integration.conftest import Tenant

T10 = datetime(2026, 3, 2, 10, 0, tzinfo=UTC)
MIN = timedelta(minutes=1)
EXCLUSION_VIOLATION = "23P01"
CHECK_VIOLATION = "23514"


async def _book(
    conn: AsyncConnection,
    t: Tenant,
    start: datetime,
    end: datetime,
    status: str = "booked",
    resource_id: uuid.UUID | None = None,
    **values: Any,
) -> uuid.UUID:
    return await factories.insert_appointment(
        conn,
        t.company_id,
        t.service_id,
        resource_id or t.resource_id,
        values.pop("client_id", t.client_id),
        start,
        end,
        status,
        **values,
    )


async def _rejected(conn: AsyncConnection, coro: Awaitable[Any], expected_state: str) -> None:
    with pytest.raises(DBAPIError) as caught:
        async with conn.begin_nested():
            await coro
    assert factories.sqlstate(caught.value) == expected_state, caught.value


async def test_T_P1_01_overlap_on_capacity_1_resource_rejected(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    await _book(db_connection, tenant, T10, T10 + 30 * MIN)
    for status in ("held", "booked", "confirmed"):
        extra: dict[str, Any] = (
            {"hold_purpose": "client", "hold_expires_at": T10} if status == "held" else {}
        )
        await _rejected(
            db_connection,
            _book(db_connection, tenant, T10 + 15 * MIN, T10 + 45 * MIN, status, **extra),
            EXCLUSION_VIOLATION,
        )


async def test_T_P1_01_capacity_1_appointments_are_exclusive(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    appointment_id = await _book(db_connection, tenant, T10, T10 + 30 * MIN)
    exclusive = await db_connection.scalar(
        text("SELECT exclusive FROM appointments WHERE id = :id"), {"id": appointment_id}
    )
    assert exclusive is True


async def test_T_P1_02_back_to_back_appointments_accepted(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    await _book(db_connection, tenant, T10, T10 + 30 * MIN)
    await _book(db_connection, tenant, T10 + 30 * MIN, T10 + 60 * MIN)
    await _book(db_connection, tenant, T10 - 30 * MIN, T10)


async def test_T_P1_03_cancelled_appointment_frees_its_slot(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    first = await _book(db_connection, tenant, T10, T10 + 30 * MIN)
    await db_connection.execute(
        text(
            "UPDATE appointments SET status = 'cancelled', cancel_reason = 'client_request' "
            "WHERE id = :id"
        ),
        {"id": first},
    )
    await _book(db_connection, tenant, T10, T10 + 30 * MIN)


async def test_T_P1_03_final_states_do_not_block(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    await _book(db_connection, tenant, T10, T10 + 30 * MIN, "completed")
    await _book(db_connection, tenant, T10, T10 + 30 * MIN, "no_show")
    await _book(
        db_connection,
        tenant,
        T10,
        T10 + 30 * MIN,
        "expired",
        hold_purpose="client",
        hold_expires_at=T10,
    )
    await _book(db_connection, tenant, T10, T10 + 30 * MIN)


async def test_T_P1_04_capacity_2_accepts_two_overlapping_rejects_third(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    desk = await factories.create_resource(db_connection, tenant.company_id, capacity=2)
    await _book(db_connection, tenant, T10, T10 + 30 * MIN, resource_id=desk)
    await _book(db_connection, tenant, T10 + 10 * MIN, T10 + 40 * MIN, resource_id=desk)
    await _rejected(
        db_connection,
        _book(db_connection, tenant, T10 + 20 * MIN, T10 + 50 * MIN, resource_id=desk),
        EXCLUSION_VIOLATION,
    )
    # Not overlapping the first one: only one concurrent appointment there.
    await _book(db_connection, tenant, T10 + 30 * MIN, T10 + 60 * MIN, resource_id=desk)


async def test_T_P1_04_capacity_n_is_checked_on_status_change(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    desk = await factories.create_resource(db_connection, tenant.company_id, capacity=2)
    await _book(db_connection, tenant, T10, T10 + 30 * MIN, resource_id=desk)
    await _book(db_connection, tenant, T10, T10 + 30 * MIN, resource_id=desk)
    third = await _book(
        db_connection,
        tenant,
        T10,
        T10 + 30 * MIN,
        "cancelled",
        resource_id=desk,
        cancel_reason="client_request",
    )
    exclusive = await db_connection.scalar(
        text("SELECT exclusive FROM appointments WHERE id = :id"), {"id": third}
    )
    assert exclusive is False
    await _rejected(
        db_connection,
        db_connection.execute(
            text("UPDATE appointments SET status = 'booked' WHERE id = :id"), {"id": third}
        ),
        EXCLUSION_VIOLATION,
    )


async def test_T_P1_06_expire_holds_expires_due_holds_and_frees_slot(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    now = T10 - 60 * MIN
    due = await _book(
        db_connection,
        tenant,
        T10,
        T10 + 30 * MIN,
        "held",
        hold_purpose="client",
        hold_expires_at=now - MIN,
    )
    other = await factories.create_resource(db_connection, tenant.company_id)
    live = await _book(
        db_connection,
        tenant,
        T10,
        T10 + 30 * MIN,
        "held",
        resource_id=other,
        hold_purpose="client",
        hold_expires_at=now + 5 * MIN,
    )

    expired = await db_connection.scalar(
        text("SELECT expire_holds(:resource_id, :now)"),
        {"resource_id": tenant.resource_id, "now": now},
    )

    assert expired == 1
    statuses: dict[uuid.UUID, str] = dict(
        (
            await db_connection.execute(
                text("SELECT id, status::text FROM appointments WHERE id IN (:a, :b)"),
                {"a": due, "b": live},
            )
        ).all()
    )
    assert statuses == {due: "expired", live: "held"}
    await _book(db_connection, tenant, T10, T10 + 30 * MIN)


async def test_T_P1_06_expire_holds_without_resource_covers_all_resources(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    now = T10
    other = await factories.create_resource(db_connection, tenant.company_id)
    for resource_id in (tenant.resource_id, other):
        await _book(
            db_connection,
            tenant,
            T10,
            T10 + 30 * MIN,
            "held",
            resource_id=resource_id,
            hold_purpose="client",
            hold_expires_at=now,
        )
    expired = await db_connection.scalar(text("SELECT expire_holds(NULL, :now)"), {"now": now})
    assert expired == 2


async def test_T_P1_07_hold_without_expiry_rejected(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    await _rejected(
        db_connection,
        _book(db_connection, tenant, T10, T10 + 30 * MIN, "held", hold_purpose="client"),
        CHECK_VIOLATION,
    )
    await _rejected(
        db_connection,
        _book(db_connection, tenant, T10, T10 + 30 * MIN, "held", hold_expires_at=T10),
        CHECK_VIOLATION,
    )


async def test_T_P1_07_cancel_without_reason_rejected(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    await _rejected(
        db_connection,
        _book(db_connection, tenant, T10, T10 + 30 * MIN, "cancelled"),
        CHECK_VIOLATION,
    )


async def test_T_P1_07_clientless_hold_only_for_waitlist_offers(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    hold: dict[str, Any] = {"hold_expires_at": T10, "client_id": None}
    await _rejected(
        db_connection,
        _book(db_connection, tenant, T10, T10 + 30 * MIN, "held", hold_purpose="client", **hold),
        CHECK_VIOLATION,
    )
    await _rejected(
        db_connection,
        _book(db_connection, tenant, T10, T10 + 30 * MIN, "booked", client_id=None),
        CHECK_VIOLATION,
    )
    offer_hold = await _book(
        db_connection, tenant, T10, T10 + 30 * MIN, "held", hold_purpose="waitlist_offer", **hold
    )
    # A released offer hold expires without ever getting a client.
    await db_connection.execute(
        text("UPDATE appointments SET status = 'expired' WHERE id = :id"), {"id": offer_hold}
    )
    await _rejected(
        db_connection,
        db_connection.execute(
            text("UPDATE appointments SET status = 'booked' WHERE id = :id"), {"id": offer_hold}
        ),
        CHECK_VIOLATION,
    )


async def test_T_P1_07_empty_period_rejected(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    await _rejected(db_connection, _book(db_connection, tenant, T10, T10), CHECK_VIOLATION)


async def _events(conn: AsyncConnection, appointment_id: uuid.UUID) -> list[tuple[object, ...]]:
    rows = await conn.execute(
        text(
            "SELECT from_status::text, to_status::text, actor_type::text, actor_id, "
            "channel::text FROM appointment_events WHERE appointment_id = :id "
            "ORDER BY created_at, id"
        ),
        {"id": appointment_id},
    )
    return [tuple(r) for r in rows]


async def _set_actor(conn: AsyncConnection, actor_type: str, actor_id: str, channel: str) -> None:
    await conn.execute(
        text(
            "SELECT set_config('app.actor_type', :t, true), set_config('app.actor_id', :i, true),"
            " set_config('app.channel', :c, true)"
        ),
        {"t": actor_type, "i": actor_id, "c": channel},
    )


async def test_T_P1_10_insert_and_status_changes_write_audit_events(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    await _set_actor(db_connection, "client", str(tenant.client_id), "whatsapp")
    appointment_id = await _book(
        db_connection,
        tenant,
        T10,
        T10 + 30 * MIN,
        "held",
        hold_purpose="client",
        hold_expires_at=T10,
    )
    await db_connection.execute(
        text("UPDATE appointments SET status = 'booked' WHERE id = :id"), {"id": appointment_id}
    )
    # Non-status updates write nothing.
    await db_connection.execute(
        text("UPDATE appointments SET party_size = 2 WHERE id = :id"), {"id": appointment_id}
    )
    await _set_actor(db_connection, "company_user", "user-7", "api")
    await db_connection.execute(
        text(
            "UPDATE appointments SET status = 'cancelled', cancel_reason = 'staff_request' "
            "WHERE id = :id"
        ),
        {"id": appointment_id},
    )

    client = str(tenant.client_id)
    assert await _events(db_connection, appointment_id) == [
        (None, "held", "client", client, "whatsapp"),
        ("held", "booked", "client", client, "whatsapp"),
        ("booked", "cancelled", "company_user", "user-7", "api"),
    ]


async def test_T_P1_10_actor_defaults_to_system(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    appointment_id = await _book(db_connection, tenant, T10, T10 + 30 * MIN)
    assert await _events(db_connection, appointment_id) == [(None, "booked", "system", None, None)]
