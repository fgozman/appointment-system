"""No-show evaluation and restrictions through the API (SPEC 10.2 Staff, BR-15;
Phase 6 T-P6-05 .. T-P6-08)."""

import uuid
from datetime import date, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import text

from appointments.services import no_shows
from tests.api.booking import PHONE, TUESDAY, Desk, commit, desk, hold, local
from tests.api.staff import set_no_show_policy, staff
from tests.fakes.clock import FakeClock
from tests.integration import factories

__all__ = ["desk", "staff"]


async def known_client(desk: Desk, **values: object) -> uuid.UUID:
    return await factories.create_client(
        desk.conn, desk.tenant.company_id, phone_e164=PHONE, **values
    )


async def no_show(desk: Desk, client_id: uuid.UUID, day: date, **values: Any) -> uuid.UUID:
    return await desk.booked(local(day, 9), client_id, status="no_show", **values)


DAYS_AGO = [date(2026, 2, d) for d in (2, 9, 16, 23)]  # four Mondays before NOW


async def client_view(
    api: httpx.AsyncClient, client_id: uuid.UUID, headers: dict[str, str]
) -> dict[str, object]:
    response = await api.get(f"/v1/clients/{client_id}", headers=headers)
    assert response.status_code == 200, response.text
    body: dict[str, object] = response.json()
    return body


# --- T-P6-05 ------------------------------------------------------------------------------


async def test_T_P6_05_count_over_the_window_with_prepaid_exempt(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    client_id = await known_client(desk)
    await no_show(desk, client_id, DAYS_AGO[0])
    await no_show(
        desk,
        client_id,
        DAYS_AGO[1],
        payment_status="partly_paid",
        paid_amount=50,
        paid_currency="RON",
    )
    await no_show(desk, client_id, date(2025, 2, 2))  # outside the 12-month window

    view = await client_view(api, client_id, staff)

    assert view["no_show_count"] == 1
    assert view["restriction"] == {
        "action": "warn",
        "limit": None,
        "until": "2027-02-02T09:00:00+02:00",
    }


async def test_T_P6_05_late_cancellations_count_only_when_enabled(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    client_id = await known_client(desk)
    start = local(DAYS_AGO[0], 9)
    await desk.booked(
        start,
        client_id,
        status="cancelled",
        cancel_reason="staff_request",
        cancelled_at=start - timedelta(minutes=30),
    )

    assert (await client_view(api, client_id, staff))["no_show_count"] == 0
    await set_no_show_policy(desk, counts_late_cancellation=True)
    assert (await client_view(api, client_id, staff))["no_show_count"] == 1


# --- T-P6-06 ------------------------------------------------------------------------------


async def test_T_P6_06_one_no_show_warns_and_still_books(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    client_id = await known_client(desk)
    await no_show(desk, client_id, DAYS_AGO[0])

    found = await no_shows.client_standing(
        desk.conn, client_id, datetime.fromisoformat("2026-03-02T09:00:00+00:00")
    )
    response = await hold(api, desk, local(TUESDAY, 9, 30))

    assert found.action == "warn"  # the session greeting warns (Phase 8)
    assert response.status_code == 201, response.text


async def test_T_P6_06_two_no_shows_allow_one_active_booking(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    client_id = await known_client(desk)
    for day in DAYS_AGO[:2]:
        await no_show(desk, client_id, day)
    await desk.set_service(max_active_per_client_service=5)
    await desk.booked(local(TUESDAY, 11), client_id)

    response = await hold(api, desk, local(TUESDAY, 9, 30))
    assert response.status_code == 201, response.text
    committed = await commit(api, desk, response.json()["id"])

    assert committed.status_code == 422, committed.text
    assert committed.json()["code"] == "client_limit"


async def test_T_P6_06_four_no_shows_block_with_the_companys_instructions(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    client_id = await known_client(desk)
    for day in DAYS_AGO:
        await no_show(desk, client_id, day)
    await set_no_show_policy(desk, restricted_client_instructions="Call 021 000 0000 to book.")

    response = await hold(api, desk, local(TUESDAY, 9, 30))

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "client_restricted"
    assert response.json()["instructions"] == "Call 021 000 0000 to book."
    found = await no_shows.client_standing(
        desk.conn, client_id, datetime.fromisoformat("2026-03-02T09:00:00+00:00")
    )
    assert found.action == "block"  # session start refuses it too (Phase 8)


async def test_T_P6_06_block_applies_at_commit(api: httpx.AsyncClient, desk: Desk) -> None:
    client_id = await known_client(desk)
    response = await hold(api, desk, local(TUESDAY, 9, 30))
    assert response.status_code == 201, response.text
    for day in DAYS_AGO:
        await no_show(desk, client_id, day)

    committed = await commit(api, desk, response.json()["id"])

    assert committed.status_code == 422, committed.text
    assert committed.json()["code"] == "client_restricted"
    assert committed.json()["instructions"] is None


async def test_T_P6_06_service_override_of_the_policy_applies(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    client_id = await known_client(desk)
    await no_show(desk, client_id, DAYS_AGO[0])
    policy = (
        '{"counts_late_cancellation": false, "window_months": 12, "prepaid_exempt": true, '
        '"actions": [{"count": 1, "action": "block"}]}'
    )
    await desk.conn.execute(
        text("UPDATE services SET no_show_policy = CAST(:p AS jsonb) WHERE id = :s"),
        {"p": policy, "s": desk.service_id},
    )

    response = await hold(api, desk, local(TUESDAY, 9, 30))

    assert response.status_code == 422
    assert response.json()["code"] == "client_restricted"
    now = datetime.fromisoformat("2026-03-02T09:00:00+00:00")
    by_service = await no_shows.client_standing(desk.conn, client_id, now, desk.service_id)
    assert by_service.action == "block"
    assert (await no_shows.client_standing(desk.conn, client_id, now)).action == "warn"


# --- T-P6-07 ------------------------------------------------------------------------------


async def test_T_P6_07_block_lifts_when_the_count_drops_below_the_threshold(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    client_id = await known_client(desk)
    for day in [date(2025, 3, 10), *DAYS_AGO[1:]]:
        await no_show(desk, client_id, day)
    assert (await hold(api, desk, local(TUESDAY, 9, 30))).status_code == 422

    clock.set(local(date(2026, 3, 10), 9))  # the March 2025 no-show leaves the window
    response = await hold(api, desk, local(TUESDAY + timedelta(days=14), 9, 30))

    assert response.status_code == 201, response.text
    view = await client_view(api, client_id, desk.tenant.headers())
    assert view["no_show_count"] == 3
    assert view["restriction"]["action"] == "limit_active"  # type: ignore[index]


# --- T-P6-08 ------------------------------------------------------------------------------


async def test_T_P6_08_staff_clear_a_restriction(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    client_id = await known_client(desk)
    for day in DAYS_AGO:
        await no_show(desk, client_id, day)

    response = await api.delete(f"/v1/clients/{client_id}/restriction", headers=staff)

    assert response.status_code == 200, response.text
    assert response.json()["no_show_count"] == 0
    assert response.json()["restriction"] is None
    assert (await hold(api, desk, local(TUESDAY, 9, 30))).status_code == 201


async def test_T_P6_08_staff_reclassify_a_no_show(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str], clock: FakeClock
) -> None:
    client_id = await known_client(desk)
    excused = await no_show(desk, client_id, DAYS_AGO[0])
    kept = await no_show(desk, client_id, DAYS_AGO[1])

    response = await api.delete(
        f"/v1/clients/{client_id}/restriction", params={"excuse": str(excused)}, headers=staff
    )

    assert response.status_code == 200, response.text
    assert (await desk.row(excused)).outcome_excused_at is not None
    assert (await desk.row(excused)).status == "no_show"
    assert (await desk.row(kept)).outcome_excused_at is None
    read = await api.get(f"/v1/appointments/{excused}", headers=staff)
    assert read.json()["outcome_excused_at"] is not None
    # the clearing forgives the rest; a no-show marked later counts again
    clock.advance(timedelta(minutes=1))
    await no_show(desk, client_id, date(2026, 3, 2), outcome_marked_at=clock.now())
    assert (await client_view(api, client_id, staff))["no_show_count"] == 1


async def test_T_P6_08_only_the_clients_no_shows_can_be_excused(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    client_id = await known_client(desk)
    other = await factories.create_client(desk.conn, desk.tenant.company_id)
    completed = await desk.booked(local(DAYS_AGO[0], 9), client_id, status="completed")
    others = await no_show(desk, other, DAYS_AGO[1])

    for appointment_id in (completed, others):
        response = await api.delete(
            f"/v1/clients/{client_id}/restriction",
            params={"excuse": str(appointment_id)},
            headers=staff,
        )
        assert response.status_code == 422, response.text
        assert response.json()["code"] == "invalid_request"


# --- Clients search -----------------------------------------------------------------------


async def test_P6_clients_search_by_contact_name_and_restriction(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    blocked = await known_client(desk, name="Ana Pop")
    for day in DAYS_AGO:
        await no_show(desk, blocked, day)
    warned = await factories.create_client(
        desk.conn, desk.tenant.company_id, name="Ion Anastasiu", email="ion@example.eu"
    )
    await no_show(desk, warned, DAYS_AGO[0])

    def ids(response: httpx.Response) -> list[str]:
        assert response.status_code == 200, response.text
        return [c["id"] for c in response.json()["items"]]

    by_phone = await api.get("/v1/clients", params={"phone": PHONE}, headers=staff)
    by_email = await api.get("/v1/clients", params={"email": "ION@example.eu"}, headers=staff)
    by_name = await api.get("/v1/clients", params={"name": "ana"}, headers=staff)
    restricted = await api.get("/v1/clients", params={"restricted": "true"}, headers=staff)
    unrestricted = await api.get("/v1/clients", params={"restricted": "false"}, headers=staff)

    assert ids(by_phone) == [str(blocked)]
    assert ids(by_email) == [str(warned)]
    assert sorted(ids(by_name)) == sorted([str(blocked), str(warned)])
    assert ids(restricted) == [str(blocked)]
    assert ids(unrestricted) == [str(warned)]
    assert by_phone.json()["items"][0]["restriction"]["action"] == "block"


async def test_P6_clients_paginate_and_stay_in_their_company(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str], tenant_b: object
) -> None:
    created = [await factories.create_client(desk.conn, desk.tenant.company_id) for _ in range(3)]

    first = await api.get("/v1/clients", params={"limit": 2}, headers=staff)
    second = await api.get(
        "/v1/clients", params={"limit": 2, "cursor": first.json()["next_cursor"]}, headers=staff
    )
    other = await api.get(f"/v1/clients/{created[0]}", headers=tenant_b.headers())  # type: ignore[attr-defined]

    listed = [c["id"] for c in first.json()["items"] + second.json()["items"]]
    assert sorted(listed) == sorted(str(c) for c in created)
    assert second.json()["next_cursor"] is None
    assert other.status_code == 404
