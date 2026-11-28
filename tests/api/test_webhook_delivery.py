"""T-P5-16: outgoing webhooks (SPEC 10.2). Events are queued per subscribed endpoint in the
transaction that causes them; the worker signs and posts them: HMAC-SHA256 over
`timestamp + "." + body`, retried with backoff (1 min doubling) until 8 attempts, then
`dead`; a manual retry requeues; every attempt carries the same event id."""

import hashlib
import hmac
import json
from datetime import timedelta
from typing import Any

import httpx
import pytest
import respx
from sqlalchemy import text

from appointments.worker.runner import Worker
from tests.api.booking import TUESDAY, Desk, commit, desk, held, local
from tests.fakes.clock import FakeClock

__all__ = ["desk"]
HOOK = "https://hooks.example.eu/appointments"


async def endpoint(
    api: httpx.AsyncClient, desk: Desk, event_types: list[str] | None = None
) -> dict[str, Any]:
    response = await api.post(
        "/v1/webhook-endpoints",
        json={"url": HOOK, "event_types": event_types or ["appointment.booked"]},
        headers=desk.tenant.headers(),
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def book(api: httpx.AsyncClient, desk: Desk, hh: int = 9) -> dict[str, Any]:
    hold_id = await held(api, desk, local(TUESDAY, hh, 30))
    response = await commit(api, desk, hold_id)
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def deliveries(desk: Desk) -> list[Any]:
    rows = await desk.conn.execute(
        text("SELECT * FROM webhook_deliveries WHERE company_id = :c ORDER BY created_at"),
        {"c": desk.tenant.company_id},
    )
    return list(rows)


async def test_T_P5_16_event_is_signed_and_delivered(
    api: httpx.AsyncClient,
    desk: Desk,
    worker: Worker,
    http_mock: respx.MockRouter,
    clock: FakeClock,
) -> None:
    hook = await endpoint(api, desk)
    route = http_mock.post(HOOK).mock(return_value=httpx.Response(204))
    booked = await book(api, desk)
    [queued] = await deliveries(desk)
    assert (queued.status, queued.event_type, queued.attempts) == (
        "pending",
        "appointment.booked",
        0,
    )

    await worker.run_once()

    request = route.calls.last.request
    timestamp = request.headers["X-Webhook-Timestamp"]
    assert timestamp == str(int(clock.now().timestamp()))
    expected = hmac.new(
        hook["secret"].encode(), timestamp.encode() + b"." + request.content, hashlib.sha256
    ).hexdigest()
    assert request.headers["X-Webhook-Signature"] == f"sha256={expected}"
    assert request.headers["X-Webhook-Id"] == str(queued.event_id)
    body = json.loads(request.content)
    assert set(body) == {"id", "type", "created_at", "company_id", "data"}
    assert (body["id"], body["type"]) == (str(queued.event_id), "appointment.booked")
    assert body["company_id"] == str(desk.tenant.company_id)
    assert body["data"]["id"] == booked["id"]
    assert body["data"]["reference_code"] == booked["reference_code"]
    assert body["data"]["start"] == "2026-03-03T09:30:00+02:00"
    [row] = await deliveries(desk)
    assert (row.status, row.attempts, row.delivered_at) == ("delivered", 1, clock.now())


async def test_T_P5_16_5xx_retries_with_backoff_then_dead_same_event_id(
    api: httpx.AsyncClient,
    desk: Desk,
    worker: Worker,
    http_mock: respx.MockRouter,
    clock: FakeClock,
) -> None:
    await endpoint(api, desk)
    route = http_mock.post(HOOK).mock(return_value=httpx.Response(503))
    await book(api, desk)
    start = clock.now()

    waits = []
    for attempt in range(1, 9):
        await worker.run_once()
        [row] = await deliveries(desk)
        assert row.attempts == attempt
        if attempt < 8:
            assert row.status == "retrying"
            assert row.last_error == "HTTP 503"
            waits.append(row.next_attempt_at - clock.now())
            clock.advance(timedelta(seconds=59))
            await worker.run_once()  # not due yet
            assert (await deliveries(desk))[0].attempts == attempt
            clock.set(row.next_attempt_at)
    assert waits == [timedelta(minutes=2**i) for i in range(7)]
    [dead] = await deliveries(desk)
    assert dead.status == "dead"
    assert len(route.calls) == 8
    assert len({c.request.headers["X-Webhook-Id"] for c in route.calls}) == 1
    assert clock.now() - start == timedelta(minutes=127)


async def test_T_P5_16_network_errors_retry_too(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, http_mock: respx.MockRouter
) -> None:
    await endpoint(api, desk)
    http_mock.post(HOOK).mock(side_effect=httpx.ConnectError("refused"))
    await book(api, desk)
    await worker.run_once()
    [row] = await deliveries(desk)
    assert (row.status, row.last_error) == ("retrying", "network error")


async def test_T_P5_16_manual_retry_requeues_a_dead_letter(
    api: httpx.AsyncClient,
    desk: Desk,
    worker: Worker,
    http_mock: respx.MockRouter,
) -> None:
    await endpoint(api, desk)
    route = http_mock.post(HOOK).mock(return_value=httpx.Response(500))
    await book(api, desk)
    await worker.run_once()
    [row] = await deliveries(desk)
    await desk.conn.execute(
        text("UPDATE webhook_deliveries SET status = 'dead', attempts = 8 WHERE id = :d"),
        {"d": row.id},
    )

    retried = await api.post(
        f"/v1/webhook-deliveries/{row.id}/retry", headers=desk.tenant.headers()
    )

    assert retried.status_code == 200, retried.text
    body = retried.json()
    assert (body["status"], body["attempts"]) == ("pending", 0)
    route.mock(return_value=httpx.Response(200))
    await worker.run_once()
    [delivered] = await deliveries(desk)
    assert delivered.status == "delivered"
    assert len({c.request.headers["X-Webhook-Id"] for c in route.calls}) == 1
    again = await api.post(f"/v1/webhook-deliveries/{row.id}/retry", headers=desk.tenant.headers())
    assert (again.status_code, again.json()["code"]) == (409, "invalid_transition")
    missing = await api.post(
        "/v1/webhook-deliveries/00000000-0000-4000-8000-000000000000/retry",
        headers=desk.tenant.headers(),
    )
    assert missing.status_code == 404


@pytest.mark.parametrize("roles", [("staff",)])
async def test_T_P5_16_retry_needs_admin(
    api: httpx.AsyncClient, desk: Desk, roles: tuple[str, ...]
) -> None:
    subject = await desk.tenant.add_user(roles)
    response = await api.post(
        "/v1/webhook-deliveries/00000000-0000-4000-8000-000000000000/retry",
        headers=desk.tenant.headers(roles, sub=subject),
    )
    assert response.status_code == 403


async def test_T_P5_16_events_follow_subscriptions_and_appointment_changes(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, http_mock: respx.MockRouter
) -> None:
    await endpoint(
        api,
        desk,
        ["appointment.confirmed", "appointment.cancelled", "appointment.rescheduled"],
    )
    http_mock.post(HOOK).mock(return_value=httpx.Response(200))
    first = await book(api, desk)
    assert await deliveries(desk) == []  # not subscribed to appointment.booked
    headers = desk.tenant.headers()
    new_hold = await held(api, desk, local(TUESDAY, 11))
    await api.post(
        f"/v1/appointments/{first['id']}/reschedule", json={"hold_id": new_hold}, headers=headers
    )
    await api.post(f"/v1/appointments/{new_hold}/cancel", headers=headers)
    types = [d.event_type for d in await deliveries(desk)]
    assert types == ["appointment.rescheduled", "appointment.cancelled"]
    rescheduled = (await deliveries(desk))[0].payload
    assert rescheduled["data"]["rescheduled_from_id"] == first["id"]


async def test_T_P5_16_suspended_company_deliveries_wait(
    api: httpx.AsyncClient,
    desk: Desk,
    worker: Worker,
    http_mock: respx.MockRouter,
) -> None:
    await endpoint(api, desk)
    route = http_mock.post(HOOK).mock(return_value=httpx.Response(200))
    await book(api, desk)
    await desk.conn.execute(
        text("UPDATE companies SET status = 'suspended', suspended_at = now() WHERE id = :c"),
        {"c": desk.tenant.company_id},
    )
    await worker.run_once()
    assert route.calls.call_count == 0
    assert (await deliveries(desk))[0].status == "pending"


async def test_T_P5_16_a_delivery_that_fails_to_process_does_not_block_the_others(
    api: httpx.AsyncClient,
    desk: Desk,
    worker: Worker,
    http_mock: respx.MockRouter,
    clock: FakeClock,
) -> None:
    """A secret no key opens (e.g. after a botched key rotation) makes processing raise;
    the deliveries due after it still go out, and it waits for the retry delay."""
    broken, working = await endpoint(api, desk), await endpoint(api, desk)
    route = http_mock.post(HOOK).mock(return_value=httpx.Response(204))
    await book(api, desk)
    await desk.conn.execute(
        text("UPDATE webhook_endpoints SET secret_ciphertext = :junk WHERE id = :e"),
        {"junk": b"\x00" * 40, "e": broken["id"]},
    )
    await desk.conn.execute(  # the broken delivery is the oldest due row
        text("UPDATE webhook_deliveries SET next_attempt_at = :t WHERE endpoint_id = :e"),
        {"t": clock.now() - timedelta(minutes=1), "e": broken["id"]},
    )

    await worker.run_once()
    await worker.run_once()

    status = {str(r.endpoint_id): (r.status, r.attempts) for r in await deliveries(desk)}
    assert status == {working["id"]: ("delivered", 1), broken["id"]: ("pending", 0)}
    assert route.call_count == 1
    assert worker.failures == {"webhooks": 1}
