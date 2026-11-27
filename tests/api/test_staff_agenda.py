"""Agenda and appointment search (SPEC 10.2 Staff; Phase 6 T-P6-01, T-P6-03)."""

from datetime import timedelta
from typing import Any

import httpx

from tests.api.booking import TUESDAY, Desk, desk, local
from tests.api.staff import MONDAY, staff
from tests.integration import factories

__all__ = ["desk", "staff"]


# --- T-P6-01 ------------------------------------------------------------------------------


async def test_T_P6_01_agenda_groups_the_days_appointments_by_resource(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    second = await desk.resource("Dr. Albu")
    client_id = await factories.create_client(desk.conn, desk.tenant.company_id, name="Ana Pop")
    late = await desk.booked(local(TUESDAY, 11), client_id, status="confirmed")
    early = await desk.booked(local(TUESDAY, 9), client_id)
    albu = await desk.booked(local(TUESDAY, 10), resource_id=second)
    await desk.booked(local(TUESDAY, 9, 30), status="cancelled", cancel_reason="staff_request")
    await desk.booked(
        local(TUESDAY, 10),
        status="expired",
        hold_purpose="client",
        hold_expires_at=local(TUESDAY, 8),
    )
    await desk.booked(local(MONDAY, 9))  # another day
    await desk.booked(local(TUESDAY, 0) - timedelta(minutes=1))  # starts on Monday

    response = await api.get("/v1/agenda", params={"date": TUESDAY.isoformat()}, headers=staff)

    assert response.status_code == 200, response.text
    agenda = response.json()
    assert agenda["date"] == "2026-03-03"
    assert agenda["time_zone"] == "Europe/Bucharest"
    assert [r["resource_name"] for r in agenda["resources"]] == ["Dr. Albu", "Dr. Popescu"]
    albu_items, popescu_items = (r["appointments"] for r in agenda["resources"])
    assert [a["id"] for a in albu_items] == [str(albu)]
    assert [(a["id"], a["status"]) for a in popescu_items] == [
        (str(early), "booked"),
        (str(late), "confirmed"),
    ]
    assert popescu_items[0]["start"] == "2026-03-03T09:00:00+02:00"
    assert popescu_items[0]["client_name"] == "Ana Pop"
    assert popescu_items[0]["service_name"] == "ORL consultation"


async def test_T_P6_01_agenda_filters_by_resource_and_defaults_to_today(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    second = await desk.resource("Dr. Albu")
    today = await desk.booked(local(MONDAY, 9), status="completed")
    await desk.booked(local(MONDAY, 10), resource_id=second)

    response = await api.get(
        "/v1/agenda", params={"resource_id": str(desk.resource_id)}, headers=staff
    )

    assert response.status_code == 200, response.text
    assert response.json()["date"] == "2026-03-02"
    resources = response.json()["resources"]
    assert [r["resource_id"] for r in resources] == [str(desk.resource_id)]
    assert [a["id"] for a in resources[0]["appointments"]] == [str(today)]


async def test_T_P6_01_agenda_needs_staff_scope(api: httpx.AsyncClient, desk: Desk) -> None:
    key = await desk.tenant.api_key(("booking",))
    response = await api.get("/v1/agenda", headers={"Authorization": f"Bearer {key}"})
    assert response.status_code == 403


# --- T-P6-03 and search -------------------------------------------------------------------


async def test_T_P6_03_outcome_missing_lists_past_unmarked_booked_and_confirmed(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    past_booked = await desk.booked(local(MONDAY, 9))
    past_confirmed = await desk.booked(local(MONDAY, 9, 30), status="confirmed")
    await desk.booked(local(MONDAY, 10), status="completed")
    await desk.booked(local(MONDAY, 10, 30), status="no_show")
    await desk.booked(local(TUESDAY, 9))  # not started yet

    response = await api.get("/v1/appointments", params={"outcome_missing": "true"}, headers=staff)

    assert response.status_code == 200, response.text
    assert [a["id"] for a in response.json()["items"]] == [str(past_booked), str(past_confirmed)]


async def test_T_P6_03_search_filters_and_paginates_by_start(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    second = await desk.resource("Dr. Albu")
    client_id = await factories.create_client(desk.conn, desk.tenant.company_id)
    first = await desk.booked(local(TUESDAY, 9), client_id)
    second_id = await desk.booked(local(TUESDAY, 9, 30), client_id, status="confirmed")
    await desk.booked(local(TUESDAY, 10), client_id, resource_id=second)
    await desk.booked(local(TUESDAY, 10, 30))  # another client
    await desk.booked(local(MONDAY, 9), client_id)  # before `from`

    params: dict[str, Any] = {
        "from": local(TUESDAY, 0).isoformat(),
        "to": local(TUESDAY, 12).isoformat(),
        "client_id": str(client_id),
        "resource_id": str(desk.resource_id),
        "status": ["booked", "confirmed"],
        "limit": 1,
    }
    page1 = await api.get("/v1/appointments", params=params, headers=staff)
    assert page1.status_code == 200, page1.text
    page2 = await api.get(
        "/v1/appointments", params=params | {"cursor": page1.json()["next_cursor"]}, headers=staff
    )

    assert [a["id"] for a in page1.json()["items"]] == [str(first)]
    assert [a["id"] for a in page2.json()["items"]] == [str(second_id)]
    assert page2.json()["next_cursor"] is None
    only_confirmed = await api.get(
        "/v1/appointments", params=params | {"status": "confirmed", "limit": 50}, headers=staff
    )
    assert [a["id"] for a in only_confirmed.json()["items"]] == [str(second_id)]


async def test_T_P6_03_search_is_staff_only(api: httpx.AsyncClient, desk: Desk) -> None:
    key = await desk.tenant.api_key(("booking",))
    response = await api.get("/v1/appointments", headers={"Authorization": f"Bearer {key}"})
    assert response.status_code == 403
