"""Commit (SPEC 10.2 `POST /v1/appointments`; BR-03, BR-04, BR-08, BR-14, BR-15;
Phase 4 T-P4-03 .. T-P4-08)."""

import json
import re
import uuid
from datetime import date, timedelta
from decimal import Decimal

import httpx
from sqlalchemy import text

from tests.api.booking import PHONE, TUESDAY, Desk, commit, desk, held, hold, local
from tests.fakes.clock import FakeClock
from tests.integration import factories

MONDAY = date(2026, 3, 2)

__all__ = ["desk"]


async def test_T_P4_03_commit_before_expiry_books_with_fee_snapshot_and_reference(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    hold_id = await held(api, desk, local(TUESDAY, 9, 30))
    clock.advance(timedelta(minutes=4, seconds=59))

    response = await commit(api, desk, hold_id, preferred_channel="whatsapp")

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["id"] == hold_id
    assert body["status"] == "booked"
    assert re.fullmatch(r"APT-[2-9A-HJ-NP-Z]{6}", body["reference_code"])
    assert body["fee"] == {"amount": "150.00", "currency": "RON", "kind": "price"}
    assert body["start"] == "2026-03-03T09:30:00+02:00"
    assert body["time_zone"] == "Europe/Bucharest"
    assert body["version"] == 2
    row = await desk.row(hold_id)
    assert (row.status, row.fee_amount, row.fee_currency, row.fee_kind) == (
        "booked",
        Decimal("150.00"),
        "RON",
        "price",
    )
    assert row.booked_at == clock.now()
    # The snapshot does not follow later fee changes.
    await desk.set_service(fee_amount=200)
    assert (await desk.row(hold_id)).fee_amount == Decimal("150.00")
    channel = await desk.conn.scalar(
        text("SELECT preferred_channel FROM clients WHERE phone_e164 = :p"), {"p": PHONE}
    )
    assert channel == "whatsapp"


async def test_T_P4_04_commit_after_expiry_returns_409_hold_expired(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    hold_id = await held(api, desk, local(TUESDAY, 9, 30))
    clock.advance(timedelta(minutes=5))

    response = await commit(api, desk, hold_id)

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "hold_expired"
    assert (await desk.row(hold_id)).status == "held"  # released by expire_holds or the job


async def test_T_P4_04_commit_of_released_hold_returns_409_hold_expired(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    hold_id = await held(api, desk, local(TUESDAY, 9, 30))
    await desk.conn.execute(
        text("UPDATE appointments SET status = 'expired' WHERE id = :id"), {"id": hold_id}
    )

    response = await commit(api, desk, hold_id)

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "hold_expired"


async def test_commit_of_unknown_hold_is_404(api: httpx.AsyncClient, desk: Desk) -> None:
    response = await commit(api, desk, "00000000-0000-4000-8000-000000000000")
    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


async def test_commit_of_booked_appointment_is_invalid_transition(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    hold_id = await held(api, desk, local(TUESDAY, 9, 30))
    assert (await commit(api, desk, hold_id)).status_code == 201

    response = await commit(api, desk, hold_id)

    assert response.status_code == 409
    assert response.json()["code"] == "invalid_transition"


async def test_T_P4_05_missing_required_booking_fields_returns_422(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    fields = [
        {"key": "patient_name", "label": "Name", "type": "text", "sensitive": False},
        {"key": "birth_date", "label": "Date of birth", "type": "date", "sensitive": True},
        {"key": "cnp", "label": "Personal ID", "type": "text", "sensitive": True},
    ]
    await desk.conn.execute(
        text("UPDATE services SET required_fields = CAST(:f AS jsonb) WHERE id = :id"),
        {"f": json.dumps(fields), "id": desk.service_id},
    )
    hold_id = await held(api, desk, local(TUESDAY, 9, 30))

    response = await commit(
        api, desk, hold_id, booking_data={"patient_name": "Ana Pop", "cnp": "  "}
    )

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "missing_fields"
    assert response.json()["missing_fields"] == ["birth_date", "cnp"]
    assert (await desk.row(hold_id)).status == "held"

    data = {"patient_name": "Ana Pop", "birth_date": "1990-01-01", "cnp": "1900101123456"}
    response = await commit(api, desk, hold_id, booking_data=data)
    assert response.status_code == 201, response.text
    assert response.json()["booking_data"] == data


async def test_T_P4_06_commit_outside_booking_window_returns_422(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    await factories.create_schedule_block(
        desk.conn, desk.tenant.company_id, desk.resource_id, 1, 13 * 60, 14 * 60, date(2026, 1, 1)
    )
    edge = local(MONDAY, 13)  # exactly now + min_lead_minutes (120)
    hold_id = await held(api, desk, edge)
    clock.advance(timedelta(minutes=1))

    response = await commit(api, desk, hold_id)

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "booking_window"
    assert (await desk.row(hold_id)).status == "held"


async def test_T_P4_07_over_per_client_limit_returns_422(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    client_id = await factories.create_client(desk.conn, desk.tenant.company_id, phone_e164=PHONE)
    await desk.booked(local(TUESDAY, 10), client_id)
    await desk.booked(local(TUESDAY, 11), client_id, status="confirmed")
    hold_id = await held(api, desk, local(TUESDAY, 9, 30))  # default limit: 2

    response = await commit(api, desk, hold_id)

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "client_limit"
    assert (await desk.row(hold_id)).status == "held"


async def test_T_P4_07_only_future_active_appointments_of_the_service_count(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    company = desk.tenant.company_id
    client_id = await factories.create_client(desk.conn, company, phone_e164=PHONE)
    other_service = await factories.create_service(desk.conn, company, name="Audiogram")
    await desk.booked(local(TUESDAY, 10), client_id)
    await desk.booked(
        local(TUESDAY, 11), client_id, status="cancelled", cancel_reason="client_request"
    )
    await desk.booked(local(MONDAY, 8), client_id)  # already over, never marked
    await factories.insert_appointment(
        desk.conn,
        company,
        other_service,
        desk.resource_id,
        client_id,
        local(TUESDAY, 11, 30),
        local(TUESDAY, 12),
    )
    hold_id = await held(api, desk, local(TUESDAY, 9, 30))

    response = await commit(api, desk, hold_id)

    assert response.status_code == 201, response.text


async def test_T_P4_07_service_override_of_the_limit_applies(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    await desk.set_service(max_active_per_client_service=1)
    client_id = await factories.create_client(desk.conn, desk.tenant.company_id, phone_e164=PHONE)
    await desk.booked(local(TUESDAY, 10), client_id)
    hold_id = await held(api, desk, local(TUESDAY, 9, 30))

    response = await commit(api, desk, hold_id)

    assert response.status_code == 422
    assert response.json()["code"] == "client_limit"


async def restrict(desk: Desk, no_shows: int, months_ago: int = 1) -> None:
    """Give the client `no_shows` no-shows (Phase 6 computes the restriction from them;
    default policy: 2 → one active booking, 4 → blocked)."""
    client_id = await desk.conn.scalar(
        text("SELECT id FROM clients WHERE phone_e164 = :p"), {"p": PHONE}
    )
    for n in range(no_shows):
        start = local(MONDAY, 9) - timedelta(days=31 * months_ago + n)
        await desk.booked(start, client_id, status="no_show")


async def test_T_P4_08_blocked_client_cannot_hold_or_commit(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    hold_id = await held(api, desk, local(TUESDAY, 9, 30))  # creates the client
    await restrict(desk, 4)

    response = await commit(api, desk, hold_id)
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "client_restricted"

    response = await hold(api, desk, local(TUESDAY, 10))
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "client_restricted"


async def test_T_P4_08_lapsed_restriction_no_longer_blocks(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    await factories.create_client(desk.conn, desk.tenant.company_id, phone_e164=PHONE)
    await restrict(desk, 4, months_ago=13)  # outside the 12-month window

    hold_id = await held(api, desk, local(TUESDAY, 9, 30))
    assert (await commit(api, desk, hold_id)).status_code == 201


async def test_T_P4_08_limit_active_restriction_lowers_the_client_limit(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    client_id = await factories.create_client(desk.conn, desk.tenant.company_id, phone_e164=PHONE)
    await desk.booked(local(TUESDAY, 10), client_id)
    await restrict(desk, 2)
    hold_id = await held(api, desk, local(TUESDAY, 9, 30))

    response = await commit(api, desk, hold_id)

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "client_limit"


async def test_T_P4_18_commit_with_repeated_idempotency_key_returns_same_appointment(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    hold_id = await held(api, desk, local(TUESDAY, 9, 30))
    headers = desk.tenant.headers() | {"Idempotency-Key": str(uuid.uuid4())}

    first = await commit(api, desk, hold_id, headers=headers, booking_data={"note": "x"})
    second = await commit(api, desk, hold_id, headers=headers, booking_data={"note": "x"})

    assert first.status_code == second.status_code == 201, second.text
    assert first.json() == second.json()
    booked_events = await desk.conn.scalar(
        text(
            "SELECT count(*) FROM appointment_events WHERE appointment_id = :a "
            "AND to_status = 'booked'"
        ),
        {"a": hold_id},
    )
    assert booked_events == 1

    different = await commit(api, desk, hold_id, headers=headers, booking_data={"note": "y"})
    assert different.status_code == 422
    assert different.json()["code"] == "idempotency_mismatch"


async def test_T_P4_18_hold_with_repeated_idempotency_key_holds_once(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    headers = desk.tenant.headers() | {"Idempotency-Key": str(uuid.uuid4())}

    first = await hold(api, desk, local(TUESDAY, 9, 30), headers=headers)
    second = await hold(api, desk, local(TUESDAY, 9, 30), headers=headers)

    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
