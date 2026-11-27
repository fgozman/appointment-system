"""Payment status (SPEC 10.2 Staff, BR-14; Phase 6 T-P6-04)."""

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

import httpx

from tests.api.booking import TUESDAY, Desk, desk, local
from tests.api.staff import MONDAY, staff

__all__ = ["desk", "staff"]


async def pay(
    api: httpx.AsyncClient,
    appointment_id: object,
    body: Mapping[str, object],
    headers: dict[str, str],
) -> httpx.Response:
    return await api.put(f"/v1/appointments/{appointment_id}/payment", json=body, headers=headers)


FEE: dict[str, Any] = {"fee_amount": 150, "fee_currency": "RON", "fee_kind": "price"}


async def test_T_P6_04_partly_paid_with_amount_and_reference(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    appointment_id = await desk.booked(local(TUESDAY, 9), **FEE)
    body = {
        "status": "partly_paid",
        "paid": {"amount": "50.00", "currency": "RON"},
        "reference": "R-17",
    }

    response = await pay(api, appointment_id, body, staff)

    assert response.status_code == 200, response.text
    found = response.json()
    assert found["payment_status"] == "partly_paid"
    assert found["paid"] == {"amount": "50.00", "currency": "RON"}
    assert found["payment_reference"] == "R-17"
    assert found["version"] == 2
    row = await desk.row(appointment_id)
    assert (row.paid_amount, row.paid_currency) == (Decimal("50.00"), "RON")


async def test_T_P6_04_partly_paid_and_paid_require_an_amount(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    appointment_id = await desk.booked(local(TUESDAY, 9), **FEE)

    for status in ("partly_paid", "paid"):
        response = await pay(api, appointment_id, {"status": status}, staff)
        assert response.status_code == 422, response.text
        assert response.json()["code"] == "invalid_request"
    assert (await desk.row(appointment_id)).payment_status == "unpaid"


async def test_T_P6_04_unpaid_clears_the_amount_and_takes_none(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    appointment_id = await desk.booked(local(TUESDAY, 9), **FEE)
    paid = {"status": "paid", "paid": {"amount": "150", "currency": "RON"}}
    assert (await pay(api, appointment_id, paid, staff)).status_code == 200

    with_amount = await pay(api, appointment_id, {"status": "unpaid", "paid": paid["paid"]}, staff)
    cleared = await pay(api, appointment_id, {"status": "unpaid"}, staff)

    assert with_amount.status_code == 422
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["paid"] is None
    assert cleared.json()["payment_status"] == "unpaid"


async def test_T_P6_04_currency_must_match_the_fee(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    appointment_id = await desk.booked(local(TUESDAY, 9), **FEE)
    body = {"status": "paid", "paid": {"amount": "30", "currency": "EUR"}}

    response = await pay(api, appointment_id, body, staff)

    assert response.status_code == 422
    assert response.json()["code"] == "invalid_request"


async def test_T_P6_04_any_currency_without_a_fee_and_after_the_outcome(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    appointment_id = await desk.booked(local(MONDAY, 9), status="no_show")
    body = {"status": "paid", "paid": {"amount": "30", "currency": "EUR"}}

    response = await pay(api, appointment_id, body, staff)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "no_show"


async def test_T_P6_04_holds_take_no_payment_and_stale_versions_are_refused(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    hold_id = await desk.booked(
        local(TUESDAY, 9),
        status="held",
        hold_purpose="client",
        hold_expires_at=local(TUESDAY, 8),
    )
    booked_id = await desk.booked(local(TUESDAY, 10), **FEE)
    body = {"status": "refunded"}

    held = await pay(api, hold_id, body, staff)
    stale = await api.put(
        f"/v1/appointments/{booked_id}/payment", json=body, headers=staff | {"If-Match": "5"}
    )

    assert held.status_code == 409
    assert held.json()["code"] == "invalid_transition"
    assert stale.status_code == 412
