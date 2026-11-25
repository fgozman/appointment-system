"""Availability API (SPEC 10.2 Booking; Phase 3 T-P3-01..15 end to end).

The domain rules are covered in `tests/unit/test_slots.py`; these tests prove the API reads
the right rows (company-wide exceptions, active appointments, effective policy, RLS) and
serialises per the contract (every response is validated against the OpenAPI document).
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import text

from tests.api.conftest import ApiTenant
from tests.integration import factories

TZ = ZoneInfo("Europe/Bucharest")
TUESDAY = date(2026, 3, 3)  # the API clock is Monday 2 March 2026, 11:00 local
DAY = {"from": "2026-03-03T00:00:00+02:00", "to": "2026-03-04T00:00:00+02:00"}


def local(day: date, hh: int, mm: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hh, mm, tzinfo=TZ)


@dataclass
class Catalogue:
    tenant: ApiTenant
    service_id: uuid.UUID
    doctor_id: uuid.UUID

    async def resource(self, name: str, *, block: bool = True, **values: Any) -> uuid.UUID:
        conn, company = self.tenant.conn, self.tenant.company_id
        resource_id = await factories.create_resource(conn, company, name=name, **values)
        await factories.link_service_resource(conn, company, self.service_id, resource_id)
        if block:
            await factories.create_schedule_block(
                conn, company, resource_id, 2, 9 * 60, 12 * 60, date(2026, 1, 1)
            )
        return resource_id

    async def appointment(self, resource_id: uuid.UUID, hh: int, mm: int, status: str) -> None:
        conn, company = self.tenant.conn, self.tenant.company_id
        client = await factories.create_client(conn, company)
        extra: dict[str, Any] = {}
        if status == "held":
            extra = {"hold_purpose": "client", "hold_expires_at": datetime(2026, 3, 3, tzinfo=UTC)}
        if status == "cancelled":
            extra = {"cancel_reason": "client_request"}
        start = local(TUESDAY, hh, mm)
        await factories.insert_appointment(
            conn,
            company,
            self.service_id,
            resource_id,
            client,
            start,
            start + timedelta(minutes=30),
            status,
            **extra,
        )


@pytest.fixture
async def catalogue(tenant_a: ApiTenant) -> Catalogue:
    """Interval service (30 min, fee) with Dr. Popescu working Tuesdays 09:00-12:00."""
    service_id = await factories.create_service(
        tenant_a.conn,
        tenant_a.company_id,
        fee_amount=150,
        fee_currency="RON",
        fee_kind="price",
    )
    cat = Catalogue(tenant_a, service_id, uuid.uuid4())
    cat.doctor_id = await cat.resource("Dr. Popescu")
    return cat


async def availability(
    api: httpx.AsyncClient, cat: Catalogue, headers: dict[str, str] | None = None, **params: Any
) -> httpx.Response:
    query: dict[str, Any] = {"service_id": str(cat.service_id), **DAY, **params}
    return await api.get("/v1/availability", params=query, headers=headers or cat.tenant.headers())


def local_starts(body: dict[str, Any]) -> list[str]:
    return [s["start"][11:16] for s in body["slots"]]


# --- T-P3-01 / T-P3-02 ---------------------------------------------------------------------


async def test_T_P3_01_availability_returns_six_slots_with_fee_and_time_zone(
    api: httpx.AsyncClient, catalogue: Catalogue
) -> None:
    response = await availability(api, catalogue)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["time_zone"] == "Europe/Bucharest"
    assert body["service_id"] == str(catalogue.service_id)
    assert body["fee"] == {"amount": "150.00", "currency": "RON", "kind": "price"}
    assert body["none_reason"] is None
    assert body["slots"][0] == {
        "start": "2026-03-03T09:00:00+02:00",
        "end": "2026-03-03T09:30:00+02:00",
        "resource_id": str(catalogue.doctor_id),
        "resource_name": "Dr. Popescu",
        "location_id": None,
    }
    assert local_starts(body) == ["09:00", "09:30", "10:00", "10:30", "11:00", "11:30"]


async def test_T_P3_02_service_buffer_spaces_slots(
    api: httpx.AsyncClient, catalogue: Catalogue
) -> None:
    await catalogue.tenant.conn.execute(
        text("UPDATE services SET buffer_minutes = 10 WHERE id = :id"),
        {"id": catalogue.service_id},
    )
    body = (await availability(api, catalogue)).json()
    assert local_starts(body) == ["09:00", "09:40", "10:20", "11:00"]


# --- T-P3-03 / T-P3-04 ---------------------------------------------------------------------


async def test_T_P3_03_company_wide_closure_applies_to_all_resources(
    api: httpx.AsyncClient, catalogue: Catalogue
) -> None:
    nurse = await catalogue.resource("Nurse")
    await factories.create_schedule_exception(
        catalogue.tenant.conn,
        catalogue.tenant.company_id,
        "closed",
        local(TUESDAY, 9),
        local(TUESDAY, 10),
    )
    await factories.create_schedule_exception(
        catalogue.tenant.conn,
        catalogue.tenant.company_id,
        "closed",
        local(TUESDAY, 11),
        local(TUESDAY, 12),
        resource_id=nurse,
    )
    body = (await availability(api, catalogue, limit=50)).json()
    by_resource = {
        name: [s["start"][11:16] for s in body["slots"] if s["resource_name"] == name]
        for name in ("Dr. Popescu", "Nurse")
    }
    assert by_resource == {
        "Dr. Popescu": ["10:00", "10:30", "11:00", "11:30"],
        "Nurse": ["10:00", "10:30"],
    }


async def test_T_P3_04_extra_opening_adds_slots(
    api: httpx.AsyncClient, catalogue: Catalogue
) -> None:
    await factories.create_schedule_exception(
        catalogue.tenant.conn,
        catalogue.tenant.company_id,
        "extra_open",
        local(TUESDAY, 15),
        local(TUESDAY, 16),
        resource_id=catalogue.doctor_id,
    )
    body = (await availability(api, catalogue, part_of_day="afternoon")).json()
    assert local_starts(body) == ["15:00", "15:30"]


# --- T-P3-05 / T-P3-06 ---------------------------------------------------------------------


async def test_T_P3_05_active_appointments_remove_slots_cancelled_do_not(
    api: httpx.AsyncClient, catalogue: Catalogue
) -> None:
    for (hh, mm), status in zip(
        ((9, 0), (9, 30), (10, 0), (10, 30), (11, 0)),
        ("held", "booked", "confirmed", "cancelled", "expired"),
        strict=True,
    ):
        await catalogue.appointment(catalogue.doctor_id, hh, mm, status)
    body = (await availability(api, catalogue)).json()
    assert local_starts(body) == ["10:30", "11:00", "11:30"]


async def test_T_P3_06_capacity_2_resource(api: httpx.AsyncClient, catalogue: Catalogue) -> None:
    desk = await catalogue.resource("Desk", capacity=2)
    await catalogue.appointment(desk, 9, 0, "booked")
    await catalogue.appointment(desk, 9, 30, "booked")
    await catalogue.appointment(desk, 9, 30, "booked")
    body = (await availability(api, catalogue, resource_id=str(desk))).json()
    assert local_starts(body)[:2] == ["09:00", "10:00"]


# --- T-P3-07 / T-P3-08 ---------------------------------------------------------------------


async def test_T_P3_07_party_size_above_seats_excludes_the_table(
    api: httpx.AsyncClient, catalogue: Catalogue
) -> None:
    await catalogue.tenant.conn.execute(
        text("UPDATE resources SET seats = 2 WHERE id = :id"), {"id": catalogue.doctor_id}
    )
    big = await catalogue.resource("Table 6", seats=6)
    body = (await availability(api, catalogue, party_size=4, limit=50)).json()
    assert {s["resource_id"] for s in body["slots"]} == {str(big)}


async def test_T_P3_08_service_lead_override_applies(
    api: httpx.AsyncClient, catalogue: Catalogue
) -> None:
    # Monday 11:00 local now; company lead 120 min; a 23 h lead leaves Tuesday from 10:00
    await catalogue.tenant.conn.execute(
        text("UPDATE services SET min_lead_minutes = 1380 WHERE id = :id"),
        {"id": catalogue.service_id},
    )
    body = (await availability(api, catalogue)).json()
    assert local_starts(body) == ["10:00", "10:30", "11:00", "11:30"]


async def test_T_P3_08_default_range_is_now_to_horizon(
    api: httpx.AsyncClient, catalogue: Catalogue
) -> None:
    query: dict[str, str | int] = {"service_id": str(catalogue.service_id), "limit": 200}
    response = await api.get("/v1/availability", params=query, headers=catalogue.tenant.headers())
    days = sorted({s["start"][:10] for s in response.json()["slots"]})
    assert days[0] == "2026-03-03"
    assert len(days) == 9  # Tuesdays within the 60-day horizon


# --- T-P3-10 -------------------------------------------------------------------------------


async def test_T_P3_10_dst_wall_times_kept_through_the_api(
    api: httpx.AsyncClient, catalogue: Catalogue
) -> None:
    conn, company = catalogue.tenant.conn, catalogue.tenant.company_id
    await factories.create_schedule_block(
        conn, company, catalogue.doctor_id, 7, 9 * 60, 10 * 60, date(2026, 1, 1)
    )
    window: dict[str, Any] = {
        "from": "2026-03-28T00:00:00+02:00",
        "to": "2026-03-30T00:00:00+03:00",
    }
    body = (await availability(api, catalogue, **window)).json()
    assert [s["start"] for s in body["slots"]] == [
        "2026-03-29T09:00:00+03:00",
        "2026-03-29T09:30:00+03:00",
    ]


# --- T-P3-12 -------------------------------------------------------------------------------


async def test_T_P3_12_default_limit_is_slots_shown_and_filters_apply(
    api: httpx.AsyncClient, catalogue: Catalogue
) -> None:
    nurse = await catalogue.resource("Nurse")
    assert len((await availability(api, catalogue)).json()["slots"]) == 6  # company default
    await catalogue.tenant.conn.execute(text("UPDATE companies SET slots_shown = 3"))
    body = (await availability(api, catalogue)).json()
    assert [(s["start"][11:16], s["resource_name"]) for s in body["slots"]] == [
        ("09:00", "Dr. Popescu"),
        ("09:00", "Nurse"),
        ("09:30", "Dr. Popescu"),
    ]
    only_nurse = (await availability(api, catalogue, resource_id=str(nurse), limit=50)).json()
    assert {s["resource_name"] for s in only_nurse["slots"]} == {"Nurse"}
    both = await availability(
        api, catalogue, resource_id=[str(nurse), str(catalogue.doctor_id)], limit=50
    )
    assert len(both.json()["slots"]) == 12
    evening = (await availability(api, catalogue, part_of_day="evening")).json()
    assert (evening["slots"], evening["none_reason"]) == ([], "no_capacity")


# --- T-P3-13 -------------------------------------------------------------------------------


async def test_T_P3_13_none_reason_no_resources(
    api: httpx.AsyncClient, catalogue: Catalogue
) -> None:
    await catalogue.tenant.conn.execute(
        text("UPDATE resources SET active = false WHERE id = :id"), {"id": catalogue.doctor_id}
    )
    body = (await availability(api, catalogue)).json()
    assert (body["slots"], body["none_reason"]) == ([], "no_resources")
    other = (await availability(api, catalogue, resource_id=str(uuid.uuid4()))).json()
    assert other["none_reason"] == "no_resources"


async def test_T_P3_13_none_reason_outside_booking_window_and_no_capacity(
    api: httpx.AsyncClient, catalogue: Catalogue
) -> None:
    far: dict[str, Any] = {"from": "2026-06-01T00:00:00+03:00", "to": "2026-06-02T00:00:00+03:00"}
    assert (await availability(api, catalogue, **far)).json()["none_reason"] == (
        "outside_booking_window"
    )
    wednesday: dict[str, Any] = {
        "from": "2026-03-04T00:00:00+02:00",
        "to": "2026-03-05T00:00:00+02:00",
    }
    assert (await availability(api, catalogue, **wednesday)).json()["none_reason"] == (
        "no_capacity"
    )


# --- Scopes, tenancy and validation ---------------------------------------------------------


async def test_availability_scopes_booking_and_conversation_keys_allowed_staff_not(
    api: httpx.AsyncClient, catalogue: Catalogue
) -> None:
    tenant = catalogue.tenant
    for scopes in (("booking",), ("conversation",)):
        key = await tenant.api_key(scopes)
        response = await availability(api, catalogue, {"Authorization": f"Bearer {key}"})
        assert response.status_code == 200, scopes
    staff = await tenant.add_user(("staff",))
    response = await availability(api, catalogue, tenant.headers(("staff",), sub=staff))
    assert (response.status_code, response.json()["code"]) == (403, "insufficient_scope")
    assert (await api.get("/v1/availability")).status_code == 401


async def test_availability_of_another_company_service_is_404(
    api: httpx.AsyncClient, catalogue: Catalogue, tenant_b: ApiTenant
) -> None:
    response = await availability(api, catalogue, tenant_b.headers())
    assert (response.status_code, response.json()["code"]) == (404, "not_found")


async def test_another_company_wide_closure_does_not_apply_rls(
    api: httpx.AsyncClient, catalogue: Catalogue, tenant_b: ApiTenant
) -> None:
    """Exceptions are matched with `resource_id IS NULL`; only RLS keeps company B's
    company-wide closure away from company A."""
    await factories.create_schedule_exception(
        tenant_b.conn, tenant_b.company_id, "closed", local(TUESDAY, 0), local(TUESDAY, 23)
    )
    assert len((await availability(api, catalogue)).json()["slots"]) == 6


async def test_availability_of_inactive_or_unknown_service_is_404(
    api: httpx.AsyncClient, catalogue: Catalogue
) -> None:
    await catalogue.tenant.conn.execute(
        text("UPDATE services SET active = false WHERE id = :id"), {"id": catalogue.service_id}
    )
    assert (await availability(api, catalogue)).status_code == 404
    catalogue.service_id = uuid.uuid4()
    assert (await availability(api, catalogue)).status_code == 404


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 201},
        {"party_size": 0},
        {"part_of_day": "night"},
        {"from": "2026-03-04T00:00:00+02:00", "to": "2026-03-03T00:00:00+02:00"},
        {"from": "2026-03-03T00:00:00"},  # no offset
    ],
)
async def test_availability_invalid_parameters_are_422(
    api: httpx.AsyncClient, catalogue: Catalogue, params: dict[str, Any]
) -> None:
    response = await availability(api, catalogue, **params)
    assert (response.status_code, response.json()["code"]) == (422, "invalid_request")


async def test_availability_of_night_range_service_is_422(
    api: httpx.AsyncClient, catalogue: Catalogue
) -> None:
    hotel = await factories.create_service(
        catalogue.tenant.conn,
        catalogue.tenant.company_id,
        slot_type="night_range",
        duration_minutes=None,
        check_in_time=time(14),
        check_out_time=time(11),
    )
    catalogue.service_id = hotel
    response = await availability(api, catalogue)
    assert (response.status_code, response.json()["code"]) == (422, "invalid_request")


# --- T-P3-14 / T-P3-15: hotel stays ---------------------------------------------------------

ARRIVAL = date(2026, 3, 10)


@dataclass
class Hotel:
    tenant: ApiTenant
    service_id: uuid.UUID
    rooms: dict[str, uuid.UUID]

    async def night(self, room: str, day: date, status: str = "booked") -> None:
        conn, company = self.tenant.conn, self.tenant.company_id
        client = await factories.create_client(conn, company)
        extra = {"cancel_reason": "client_request"} if status == "cancelled" else {}
        await factories.insert_appointment(
            conn,
            company,
            self.service_id,
            self.rooms[room],
            client,
            local(day, 14),
            local(day + timedelta(days=1), 11),
            status,
            **extra,
        )


@pytest.fixture
async def hotel(tenant_a: ApiTenant) -> Hotel:
    conn, company = tenant_a.conn, tenant_a.company_id
    service_id = await factories.create_service(
        conn,
        company,
        name="Room reservation",
        slot_type="night_range",
        duration_minutes=None,
        check_in_time=time(14),
        check_out_time=time(11),
    )
    rooms: dict[str, uuid.UUID] = {}
    for name, room_type, seats in (
        ("101", "double", 2),
        ("102", "double", 2),
        ("201", "suite", 4),
    ):
        rooms[name] = await factories.create_resource(
            conn, company, kind="asset", name=name, room_type=room_type, seats=seats
        )
        await factories.link_service_resource(conn, company, service_id, rooms[name])
    return Hotel(tenant_a, service_id, rooms)


async def stays(api: httpx.AsyncClient, hotel: Hotel, **params: Any) -> httpx.Response:
    query = {
        "service_id": str(hotel.service_id),
        "check_in": ARRIVAL.isoformat(),
        "check_out": (ARRIVAL + timedelta(days=3)).isoformat(),
        "guests": 2,
        **params,
    }
    return await api.get("/v1/stay-availability", params=query, headers=hotel.tenant.headers())


async def test_T_P3_14_stay_search_returns_rooms_free_every_night(
    api: httpx.AsyncClient, hotel: Hotel
) -> None:
    await hotel.night("101", ARRIVAL + timedelta(days=1))  # partly booked
    await hotel.night("102", ARRIVAL, "cancelled")
    response = await stays(api, hotel)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["check_in_at"] == "2026-03-10T14:00:00+02:00"
    assert body["check_out_at"] == "2026-03-13T11:00:00+02:00"
    assert (body["nights"], body["time_zone"], body["none_reason"]) == (
        3,
        "Europe/Bucharest",
        None,
    )
    assert body["rooms"] == [
        {"resource_id": str(hotel.rooms["102"]), "name": "102", "room_type": "double", "seats": 2},
        {"resource_id": str(hotel.rooms["201"]), "name": "201", "room_type": "suite", "seats": 4},
    ]
    four = (await stays(api, hotel, guests=4)).json()
    assert [r["name"] for r in four["rooms"]] == ["201"]


async def test_T_P3_14_closed_room_and_no_rooms_left(api: httpx.AsyncClient, hotel: Hotel) -> None:
    await factories.create_schedule_exception(
        hotel.tenant.conn, hotel.tenant.company_id, "closed", local(ARRIVAL, 0), local(ARRIVAL, 23)
    )  # whole hotel closed on the arrival day
    body = (await stays(api, hotel)).json()
    assert (body["rooms"], body["none_reason"]) == ([], "no_capacity")
    assert (await stays(api, hotel, guests=5)).json()["none_reason"] == "no_resources"


async def test_T_P3_15_stay_rule_violation_is_422_with_violations(
    api: httpx.AsyncClient, hotel: Hotel
) -> None:
    conn, company = hotel.tenant.conn, hotel.tenant.company_id
    await factories.create_stay_rule(conn, company, "double", ARRIVAL, ARRIVAL, min_nights=4)
    partly = (await stays(api, hotel)).json()
    assert [r["name"] for r in partly["rooms"]] == ["201"]  # doubles ruled out, suite fine
    await factories.create_stay_rule(
        conn, company, "suite", date(2026, 3, 1), date(2026, 3, 31), closed_to_arrival=True
    )
    response = await stays(api, hotel)
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "stay_rule_violation"
    assert body["violations"] == [
        {"room_type": "double", "rule": "min_nights"},
        {"room_type": "suite", "rule": "closed_to_arrival"},
    ]


@pytest.mark.parametrize(
    "params",
    [
        {"check_out": ARRIVAL.isoformat()},  # zero nights
        {"guests": 0},
        {"check_in": "10/03/2026"},
    ],
)
async def test_stay_availability_invalid_parameters_are_422(
    api: httpx.AsyncClient, hotel: Hotel, params: dict[str, Any]
) -> None:
    response = await stays(api, hotel, **params)
    assert (response.status_code, response.json()["code"]) == (422, "invalid_request")


async def test_stay_availability_of_interval_service_is_422(
    api: httpx.AsyncClient, hotel: Hotel
) -> None:
    hotel.service_id = await factories.create_service(hotel.tenant.conn, hotel.tenant.company_id)
    response = await stays(api, hotel)
    assert (response.status_code, response.json()["code"]) == (422, "invalid_request")


async def test_stay_availability_needs_booking_or_conversation_scope(
    api: httpx.AsyncClient, hotel: Hotel
) -> None:
    staff = await hotel.tenant.add_user(("staff",))
    response = await api.get(
        "/v1/stay-availability",
        params={
            "service_id": str(hotel.service_id),
            "check_in": "2026-03-10",
            "check_out": "2026-03-11",
        },
        headers=hotel.tenant.headers(("staff",), sub=staff),
    )
    assert (response.status_code, response.json()["code"]) == (403, "insufficient_scope")
