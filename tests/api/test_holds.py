"""Holds (SPEC 10.2 `POST/DELETE /v1/holds`; BR-03, BR-04; Phase 4 T-P4-01, T-P4-02,
T-P4-06, T-P4-16)."""

import uuid
from datetime import datetime, time, timedelta

import httpx
import pytest
from sqlalchemy import text

from tests.api.booking import PHONE, TUESDAY, Desk, desk, hold, local, utc
from tests.api.conftest import NOW
from tests.fakes.waitlist import RecordingWaitlist

__all__ = ["desk"]


@pytest.mark.parametrize(("override", "minutes"), [(None, 5), (12, 12)])
async def test_T_P4_01_hold_is_held_until_now_plus_hold_minutes(
    api: httpx.AsyncClient, desk: Desk, override: int | None, minutes: int
) -> None:
    await desk.set_service(hold_minutes=override)

    response = await hold(api, desk, local(TUESDAY, 9, 30))

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "held"
    assert body["start"] == "2026-03-03T09:30:00+02:00"
    assert body["end"] == "2026-03-03T10:00:00+02:00"
    assert body["time_zone"] == "Europe/Bucharest"
    assert body["resource_id"] == str(desk.resource_id)
    assert utc(body["hold_expires_at"]) == NOW + timedelta(minutes=minutes)
    row = await desk.row(body["id"])
    assert row.status == "held"
    assert row.hold_purpose == "client"
    assert row.hold_expires_at == NOW + timedelta(minutes=minutes)
    assert row.created_via == "api"
    assert str(row.client_id) == body["client_id"]


async def test_T_P4_01_hold_finds_or_creates_the_client_by_phone(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    first = (await hold(api, desk, local(TUESDAY, 9))).json()
    second = (await hold(api, desk, local(TUESDAY, 10))).json()

    assert first["client_id"] == second["client_id"]
    count = await desk.conn.scalar(
        text("SELECT count(*) FROM clients WHERE phone_e164 = :p"),
        {"p": PHONE},
    )
    assert count == 1


async def test_T_P4_02_hold_on_taken_slot_returns_409_with_nearest_alternatives(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    other = await desk.resource("Dr. Ionescu")
    await desk.booked(local(TUESDAY, 9, 30))

    response = await hold(api, desk, local(TUESDAY, 9, 30))

    assert response.status_code == 409, response.text
    body = response.json()
    assert body["code"] == "slot_taken"
    nearest = [(a["start"][11:16], a["resource_name"]) for a in body["alternatives"]]
    assert nearest == [  # by distance to 09:30, then start, then name; slots_shown = 6
        ("09:30", "Dr. Ionescu"),
        ("09:00", "Dr. Ionescu"),
        ("09:00", "Dr. Popescu"),
        ("10:00", "Dr. Ionescu"),
        ("10:00", "Dr. Popescu"),
        ("10:30", "Dr. Ionescu"),
    ]
    assert body["alternatives"][0] == {
        "start": "2026-03-03T09:30:00+02:00",
        "end": "2026-03-03T10:00:00+02:00",
        "resource_id": str(other),
        "resource_name": "Dr. Ionescu",
        "location_id": None,
    }


async def test_T_P4_02_start_that_is_not_a_slot_is_slot_taken(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    for start in (local(TUESDAY, 9, 10), local(TUESDAY, 12)):  # off the grid; after hours
        response = await hold(api, desk, start)
        assert response.status_code == 409, response.text
        assert response.json()["code"] == "slot_taken"
        assert response.json()["alternatives"]


async def test_BR04_expired_hold_is_released_before_a_new_hold(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    stale = await desk.booked(
        local(TUESDAY, 9, 30),
        status="held",
        hold_purpose="client",
        hold_expires_at=NOW - timedelta(seconds=1),
    )

    response = await hold(api, desk, local(TUESDAY, 9, 30))

    assert response.status_code == 201, response.text
    assert (await desk.row(stale)).status == "expired"


@pytest.mark.parametrize(
    "start",
    [
        NOW + timedelta(minutes=119),  # before now + min_lead_minutes (120)
        local(TUESDAY, 9) + timedelta(days=63),  # after now + max_horizon_days (60)
    ],
)
async def test_T_P4_06_hold_outside_booking_window_returns_422(
    api: httpx.AsyncClient, desk: Desk, start: datetime
) -> None:
    response = await hold(api, desk, start)

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "booking_window"


async def test_hold_needs_a_valid_client_contact(api: httpx.AsyncClient, desk: Desk) -> None:
    for client in ({"name": "Ana"}, {"phone": "0721234567"}):
        response = await hold(api, desk, local(TUESDAY, 9), client=client)
        assert response.status_code == 422, response.text
        assert response.json()["code"] == "invalid_request"


async def test_night_range_services_cannot_be_held(api: httpx.AsyncClient, desk: Desk) -> None:
    await desk.set_service(
        slot_type="night_range",
        duration_minutes=None,
        check_in_time=time(14),
        check_out_time=time(11),
    )
    response = await hold(api, desk, local(TUESDAY, 9))
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "invalid_request"


async def test_T_P4_16_releasing_a_hold_expires_it_and_frees_the_slot(
    api: httpx.AsyncClient, desk: Desk, waitlist: RecordingWaitlist
) -> None:
    first = (await hold(api, desk, local(TUESDAY, 9, 30))).json()

    response = await api.delete(f"/v1/holds/{first['id']}", headers=desk.tenant.headers())

    assert response.status_code == 204, response.text
    assert (await desk.row(first["id"])).status == "expired"
    assert [str(a["id"]) for a in waitlist.freed] == [first["id"]]
    again = await hold(api, desk, local(TUESDAY, 9, 30), client={"phone": "+40731234567"})
    assert again.status_code == 201, again.text


async def test_T_P4_16_releasing_twice_is_a_no_op(api: httpx.AsyncClient, desk: Desk) -> None:
    hold_id = (await hold(api, desk, local(TUESDAY, 9, 30))).json()["id"]
    headers = desk.tenant.headers()
    assert (await api.delete(f"/v1/holds/{hold_id}", headers=headers)).status_code == 204

    assert (await api.delete(f"/v1/holds/{hold_id}", headers=headers)).status_code == 204


async def test_T_P4_16_booked_or_unknown_holds_cannot_be_released(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    headers = desk.tenant.headers()
    booked = await desk.booked(local(TUESDAY, 10))

    response = await api.delete(f"/v1/holds/{booked}", headers=headers)
    assert response.status_code == 409
    assert response.json()["code"] == "invalid_transition"

    unknown = await api.delete(f"/v1/holds/{uuid.uuid4()}", headers=headers)
    assert unknown.status_code == 404
