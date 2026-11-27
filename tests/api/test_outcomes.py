"""Outcomes and the audit trail (SPEC 10.2 Staff, BR-15; Phase 6 T-P6-02, T-P6-10)."""

import httpx
from sqlalchemy import text

from tests.api.booking import TUESDAY, Desk, commit, desk, held, local
from tests.api.staff import MONDAY, staff, subscribe, webhook_types
from tests.fakes.clock import FakeClock

__all__ = ["desk", "staff"]


async def outcome(
    api: httpx.AsyncClient, appointment_id: object, value: str, headers: dict[str, str]
) -> httpx.Response:
    return await api.post(
        f"/v1/appointments/{appointment_id}/outcome", json={"outcome": value}, headers=headers
    )


async def test_T_P6_02_outcome_before_start_is_not_yet_started(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    appointment_id = await desk.booked(local(TUESDAY, 9))

    response = await outcome(api, appointment_id, "completed", staff)

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "not_yet_started"
    assert (await desk.row(appointment_id)).status == "booked"


async def test_T_P6_02_valid_marks_set_completed_and_no_show(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    await subscribe(desk, "appointment.completed", "appointment.no_show")
    attended = await desk.booked(local(MONDAY, 9))
    missed = await desk.booked(local(MONDAY, 9, 30), status="confirmed")

    done = await outcome(api, attended, "completed", staff)
    absent = await outcome(api, missed, "no_show", staff)

    assert done.status_code == 200, done.text
    assert done.json()["status"] == "completed"
    assert done.json()["outcome_marked_at"] is not None
    assert absent.status_code == 200, absent.text
    assert absent.json()["status"] == "no_show"
    row = await desk.row(missed)
    assert row.outcome_marked_by_type == "company_user"
    assert row.outcome_marked_by_id is not None
    assert row.version == 2
    assert sorted(await webhook_types(desk)) == ["appointment.completed", "appointment.no_show"]


async def test_T_P6_02_outcome_at_exactly_the_start_is_allowed(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    appointment_id = await desk.booked(local(TUESDAY, 9))
    clock.set(local(TUESDAY, 9))

    response = await outcome(api, appointment_id, "no_show", desk.tenant.headers())

    assert response.status_code == 200, response.text


async def test_T_P6_02_second_marking_is_already_marked(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    appointment_id = await desk.booked(local(MONDAY, 9))
    assert (await outcome(api, appointment_id, "no_show", staff)).status_code == 200

    for value in ("completed", "no_show"):
        response = await outcome(api, appointment_id, value, staff)
        assert response.status_code == 422, response.text
        assert response.json()["code"] == "already_marked"
    assert (await desk.row(appointment_id)).status == "no_show"


async def test_T_P6_02_cancelled_appointment_cannot_be_marked(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    appointment_id = await desk.booked(
        local(MONDAY, 9), status="cancelled", cancel_reason="staff_request"
    )

    response = await outcome(api, appointment_id, "completed", staff)

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "invalid_transition"


async def test_T_P6_02_outcome_checks_if_match_scope_and_tenant(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    appointment_id = await desk.booked(local(MONDAY, 9))
    booking_key = await desk.tenant.api_key(("booking",))

    stale = await api.post(
        f"/v1/appointments/{appointment_id}/outcome",
        json={"outcome": "completed"},
        headers=staff | {"If-Match": '"7"'},
    )
    forbidden = await outcome(
        api, appointment_id, "completed", {"Authorization": f"Bearer {booking_key}"}
    )
    unknown = await outcome(api, "00000000-0000-4000-8000-000000000000", "completed", staff)
    invalid = await outcome(api, appointment_id, "cancelled", staff)

    assert stale.status_code == 412
    assert forbidden.status_code == 403
    assert forbidden.json()["code"] == "insufficient_scope"
    assert unknown.status_code == 404
    assert invalid.status_code == 422
    assert invalid.json()["code"] == "invalid_request"


async def test_T_P6_02_staff_api_key_marks_with_its_actor(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    appointment_id = await desk.booked(local(MONDAY, 9))
    key = await desk.tenant.api_key(("staff",))

    response = await outcome(api, appointment_id, "completed", {"Authorization": f"Bearer {key}"})

    assert response.status_code == 200, response.text
    assert (await desk.row(appointment_id)).outcome_marked_by_type == "api_key"


# --- T-P6-10 ------------------------------------------------------------------------------


async def test_T_P6_10_events_return_the_audit_trail_in_order(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    hold_id = await held(api, desk, local(TUESDAY, 9, 30))
    assert (await commit(api, desk, hold_id)).status_code == 201
    clock.set(local(TUESDAY, 9, 45))
    staff = desk.tenant.headers()  # minted after the clock moved
    assert (await outcome(api, hold_id, "completed", staff)).status_code == 200

    response = await api.get(f"/v1/appointments/{hold_id}/events", headers=staff)

    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert [(e["from_status"], e["to_status"]) for e in items] == [
        (None, "held"),
        ("held", "booked"),
        ("booked", "completed"),
    ]
    assert items[-1]["actor_type"] == "company_user"
    assert items[0]["actor_type"] == "company_user"  # the company admin's token held it
    assert all(e["channel"] == "api" for e in items)


async def test_T_P6_10_events_paginate_and_admin_api_key_may_read(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    hold_id = await held(api, desk, local(TUESDAY, 9, 30))
    assert (await commit(api, desk, hold_id)).status_code == 201
    admin_key = await desk.tenant.api_key(("admin",))
    headers = {"Authorization": f"Bearer {admin_key}"}

    first = await api.get(f"/v1/appointments/{hold_id}/events?limit=1", headers=headers)
    assert first.status_code == 200, first.text
    cursor = first.json()["next_cursor"]
    second = await api.get(
        f"/v1/appointments/{hold_id}/events", params={"limit": 1, "cursor": cursor}, headers=headers
    )

    assert [e["to_status"] for e in first.json()["items"] + second.json()["items"]] == [
        "held",
        "booked",
    ]
    assert second.json()["next_cursor"] is None


async def test_T_P6_10_events_of_another_company_are_404(
    api: httpx.AsyncClient, desk: Desk, tenant_b: object
) -> None:
    hold_id = await held(api, desk, local(TUESDAY, 9, 30))
    other = tenant_b.headers()  # type: ignore[attr-defined]

    response = await api.get(f"/v1/appointments/{hold_id}/events", headers=other)

    assert response.status_code == 404
    count = await desk.conn.scalar(
        text("SELECT count(*) FROM appointment_events WHERE appointment_id = :a"), {"a": hold_id}
    )
    assert count == 1
