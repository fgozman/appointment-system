"""Waitlist (SPEC Flow D, BR-16, Phase 7): T-P7-01 .. T-P7-10.

The API clock is Monday 2 March 2026 09:00 UTC (11:00 in Europe/Bucharest). The desk works
Tuesdays 09:00-12:00 local; the service lasts 30 minutes.
"""

import json
import uuid
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from appointments.services.notices import Notices
from appointments.services.waitlist import Waitlist
from tests.api.booking import PHONE, TUESDAY, Desk, desk, hold, local, utc
from tests.api.conftest import PUBLIC_BASE_URL
from tests.api.test_appointment_actions import client_token
from tests.fakes.clock import FakeClock
from tests.fakes.messaging import FakeMessaging
from tests.fakes.random import FakeRandomSource
from tests.integration import factories

__all__ = ["desk"]

NEXT_TUESDAY = TUESDAY + timedelta(days=7)


@pytest.fixture
def waitlist(clock: FakeClock) -> Waitlist:
    """The real capacity-freed hook (replaces the recording fake of earlier phases)."""
    return Waitlist(clock, FakeRandomSource(seed=7), Notices(PUBLIC_BASE_URL))


def phone(i: int) -> str:
    return f"+4072100{i:04d}"


async def set_waitlist_policy(desk: Desk, **changes: Any) -> None:
    await desk.conn.execute(
        text(
            "UPDATE companies SET waitlist_policy = waitlist_policy || CAST(:p AS jsonb) "
            "WHERE id = :c"
        ),
        {"p": json.dumps(changes), "c": desk.tenant.company_id},
    )


async def cancel(api: httpx.AsyncClient, desk: Desk, appointment_id: uuid.UUID) -> None:
    """Staff cancel: frees the slot (Flow D 1)."""
    response = await api.post(
        f"/v1/appointments/{appointment_id}/cancel", headers=desk.tenant.headers()
    )
    assert response.status_code == 200, response.text


async def offers(desk: Desk) -> list[Any]:
    """Offers with their entry's client phone, in the order they were made."""
    rows = await desk.conn.execute(
        text(
            "SELECT o.*, c.phone_e164 AS phone, e.status AS entry_status FROM waitlist_offers o "
            "JOIN waitlist_entries e ON e.id = o.entry_id JOIN clients c ON c.id = e.client_id "
            "WHERE o.company_id = :c ORDER BY o.offered_at, e.joined_at"
        ),
        {"c": desk.tenant.company_id},
    )
    return list(rows)


async def waitlist_holds(desk: Desk) -> list[Any]:
    rows = await desk.conn.execute(
        text(
            "SELECT * FROM appointments WHERE company_id = :c AND hold_purpose = 'waitlist_offer'"
        ),
        {"c": desk.tenant.company_id},
    )
    return list(rows)


async def freed(
    api: httpx.AsyncClient, desk: Desk, hh: int = 9, mm: int = 30, day: Any = TUESDAY
) -> uuid.UUID:
    """A booked appointment, cancelled by staff."""
    appointment_id = await desk.booked(local(day, hh, mm))
    await cancel(api, desk, appointment_id)
    return appointment_id


def entry_body(desk: Desk, phone: str = PHONE, **values: Any) -> dict[str, Any]:
    return {
        "service_id": str(desk.service_id),
        "from": local(TUESDAY, 9).isoformat(),
        "to": local(TUESDAY, 12).isoformat(),
        "client": {"phone": phone, "name": "Ana Pop"},
        "consents": ["sms"],
        **values,
    }


async def join(
    api: httpx.AsyncClient, desk: Desk, phone: str = PHONE, **values: Any
) -> httpx.Response:
    body = entry_body(desk, phone, **values)
    return await api.post("/v1/waitlist-entries", json=body, headers=desk.tenant.headers())


async def joined(api: httpx.AsyncClient, desk: Desk, phone: str = PHONE, **values: Any) -> str:
    response = await join(api, desk, phone, **values)
    assert response.status_code == 201, response.text
    entry_id: str = response.json()["id"]
    return entry_id


async def notification_keys(desk: Desk) -> list[str]:
    rows = await desk.conn.scalars(
        text("SELECT template_key FROM notifications WHERE company_id = :c ORDER BY created_at"),
        {"c": desk.tenant.company_id},
    )
    return list(rows)


# --- T-P7-01 -------------------------------------------------------------------------------


async def test_T_P7_01_join_records_a_waiting_entry_and_confirms_it(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    response = await join(
        api, desk, party_size=2, preferred_times=[{"start": "09:00", "end": "10:00"}]
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "waiting"
    assert body["service_id"] == str(desk.service_id)
    assert body["resource_id"] is None
    assert body["from"] == local(TUESDAY, 9).isoformat()
    assert body["to"] == local(TUESDAY, 12).isoformat()
    assert body["expires_at"] == local(TUESDAY, 12).isoformat()
    assert body["time_zone"] == "Europe/Bucharest"
    assert body["party_size"] == 2
    assert body["preferred_times"] == [{"weekdays": None, "start": "09:00", "end": "10:00"}]
    assert await notification_keys(desk) == ["waitlist_joined"]
    variables = await desk.conn.scalar(
        text("SELECT variables FROM notifications WHERE template_key = 'waitlist_joined'")
    )
    assert variables["waitlist_until"] == "2026-03-03 12:00"
    assert variables["waitlist_from"] == "2026-03-03 09:00"


async def test_T_P7_01_over_the_limit_is_waitlist_limit(api: httpx.AsyncClient, desk: Desk) -> None:
    for _ in range(3):  # max_waitlist_per_client defaults to 3
        await joined(api, desk)

    response = await join(api, desk)

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "waitlist_limit"


async def test_T_P7_01_leave_withdraws_and_frees_a_place(
    api: httpx.AsyncClient, desk: Desk, messaging: FakeMessaging
) -> None:
    entries = [await joined(api, desk) for _ in range(3)]
    token = await client_token(api, desk, messaging)
    key = await desk.tenant.api_key(("booking",))
    as_client = {"Authorization": f"Bearer {key}", "X-Client-Token": token}

    left = await api.delete(f"/v1/waitlist-entries/{entries[0]}", headers=as_client)
    again = await api.delete(f"/v1/waitlist-entries/{entries[0]}", headers=as_client)
    read = await api.get(f"/v1/waitlist-entries/{entries[0]}", headers=as_client)

    assert (left.status_code, again.status_code) == (204, 204)
    assert read.status_code == 200, read.text
    assert read.json()["status"] == "withdrawn"
    assert (await join(api, desk)).status_code == 201


async def test_T_P7_01_reading_needs_the_clients_token_or_staff(
    api: httpx.AsyncClient, desk: Desk, messaging: FakeMessaging
) -> None:
    entry_id = await joined(api, desk)
    await joined(api, desk, phone="+40731234567")
    other = await client_token(api, desk, messaging, "+40731234567")
    key = await desk.tenant.api_key(("booking",))
    booking = {"Authorization": f"Bearer {key}"}

    no_token = await api.get(f"/v1/waitlist-entries/{entry_id}", headers=booking)
    other_client = await api.get(
        f"/v1/waitlist-entries/{entry_id}", headers=booking | {"X-Client-Token": other}
    )
    staff = await api.get(f"/v1/waitlist-entries/{entry_id}", headers=desk.tenant.headers())

    assert no_token.status_code == 401
    assert other_client.status_code == 404
    assert staff.status_code == 200


async def test_T_P7_01_join_validation(api: httpx.AsyncClient, desk: Desk) -> None:
    backwards = await join(
        api, desk, **{"from": local(TUESDAY, 12).isoformat(), "to": local(TUESDAY, 9).isoformat()}
    )
    past = await join(
        api,
        desk,
        **{
            "from": local(TUESDAY.replace(day=1), 9).isoformat(),
            "to": local(TUESDAY.replace(day=1), 10).isoformat(),
        },
    )
    bad_times = await join(api, desk, preferred_times=[{"start": "10:00", "end": "09:00"}])
    await desk.set_service(
        required_fields='[{"key": "reason", "label": "Reason", "type": "text", "sensitive": false}]'
    )
    missing = await join(api, desk)

    assert backwards.status_code == 422
    assert past.status_code == 422
    assert bad_times.status_code == 422
    assert missing.status_code == 422
    assert missing.json()["code"] == "missing_fields"


# --- T-P8-06: a waitlist only for scheduled times ----------------------------------------


@pytest.mark.parametrize(
    "values",
    [
        {
            "from": local(TUESDAY + timedelta(days=1), 0),
            "to": local(TUESDAY + timedelta(days=2), 0),
        },
        {"from": local(TUESDAY, 12), "to": local(TUESDAY + timedelta(days=1), 0)},  # after hours
        {"preferred_times": [{"start": "14:00", "end": "16:00"}]},  # never open then
        {
            "from": local(TUESDAY + timedelta(days=70), 9),
            "to": local(TUESDAY + timedelta(days=71), 9),
        },
    ],
    ids=["closed-day", "after-hours", "preferred-times-closed", "beyond-booking-window"],
)
async def test_T_P8_06_join_without_a_scheduled_time_is_outside_schedule(
    api: httpx.AsyncClient, desk: Desk, values: dict[str, Any]
) -> None:
    body = {k: v.isoformat() if hasattr(v, "isoformat") else v for k, v in values.items()}
    response = await join(api, desk, **body)

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "outside_schedule"
    assert await notification_keys(desk) == []


async def test_T_P8_06_outside_schedule_is_checked_before_missing_fields(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    await desk.set_service(
        required_fields='[{"key": "reason", "label": "Reason", "type": "text", "sensitive": false}]'
    )
    wednesday = TUESDAY + timedelta(days=1)
    response = await join(
        api,
        desk,
        **{"from": local(wednesday, 9).isoformat(), "to": local(wednesday, 12).isoformat()},
    )
    assert response.json()["code"] == "outside_schedule"


async def test_T_P8_06_a_partly_open_range_is_kept_whole(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    """Taken times count: a fully booked Tuesday is part of the schedule."""
    for minutes in range(0, 180, 30):
        await desk.booked(local(TUESDAY, 9 + minutes // 60, minutes % 60))
    sunday = TUESDAY + timedelta(days=5)  # Wednesday to Saturday are closed

    response = await join(
        api, desk, **{"from": local(TUESDAY, 0).isoformat(), "to": local(sunday, 0).isoformat()}
    )

    assert response.status_code == 201, response.text
    assert response.json()["from"] == local(TUESDAY, 0).isoformat()
    assert response.json()["to"] == local(sunday, 0).isoformat()


# --- T-P7-02 -------------------------------------------------------------------------------


async def test_T_P7_02_a_freed_slot_finds_matching_entries_only(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    await desk.conn.execute(
        text("UPDATE resources SET seats = 2 WHERE id = :r"), {"r": desk.resource_id}
    )
    other_resource = await desk.resource("Dr. Ionescu")
    other_service = await factories.create_service(desk.conn, desk.tenant.company_id, name="X")
    await factories.link_service_resource(
        desk.conn, desk.tenant.company_id, other_service, desk.resource_id
    )
    await joined(api, desk, phone(1))  # matches
    await joined(api, desk, phone(2), resource_id=str(desk.resource_id), party_size=2)  # matches
    await joined(api, desk, phone(3), resource_id=str(other_resource))
    await joined(api, desk, phone(4), **{"from": local(TUESDAY, 10).isoformat()})
    await joined(api, desk, phone(5), preferred_times=[{"start": "10:00", "end": "12:00"}])
    await joined(api, desk, phone(6), party_size=3)
    await joined(api, desk, phone(7), service_id=str(other_service))
    await joined(api, desk, phone(8), **{"to": local(TUESDAY, 9, 30).isoformat()})  # end excl.
    tuesdays = [{"weekdays": [2], "start": "09:30", "end": "24:00"}]
    await joined(api, desk, phone(9), preferred_times=tuesdays)  # matches

    await freed(api, desk)

    found = await offers(desk)
    assert sorted(o.phone for o in found) == [phone(1), phone(2), phone(9)]
    assert {o.status for o in found} == {"open"}
    assert {o.entry_status for o in found} == {"offered"}
    assert {o.resource_id for o in found} == {desk.resource_id}
    assert {o.period.lower for o in found} == {utc(local(TUESDAY, 9, 30).isoformat())}


async def test_T_P7_02_a_slot_no_longer_free_offers_nothing(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    await joined(api, desk)
    await desk.conn.execute(
        text("UPDATE resources SET capacity = 2 WHERE id = :r"), {"r": desk.resource_id}
    )
    first = await desk.booked(local(TUESDAY, 9, 30))
    await desk.booked(local(TUESDAY, 9, 30))
    await desk.booked(local(TUESDAY, 9, 30), status="cancelled", cancel_reason="client_request")
    await desk.conn.execute(
        text("UPDATE resources SET capacity = 1 WHERE id = :r"), {"r": desk.resource_id}
    )

    await cancel(api, desk, first)  # one of two left: still no room at capacity 1

    assert await offers(desk) == []


async def test_T_P7_02_outside_the_booking_window_offers_nothing(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    await joined(api, desk)
    appointment_id = await desk.booked(local(TUESDAY, 9, 30))
    clock.set(local(TUESDAY, 8))  # 90 minutes before: inside min_lead_minutes (120)

    await cancel(api, desk, appointment_id)

    assert await offers(desk) == []


async def test_T_P7_02_a_released_client_hold_is_offered_too(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    await joined(api, desk)
    body = {
        "service_id": str(desk.service_id),
        "resource_id": str(desk.resource_id),
        "start": local(TUESDAY, 9, 30).isoformat(),
        "client": {"phone": phone(50)},
    }
    hold = (await api.post("/v1/holds", json=body, headers=desk.tenant.headers())).json()

    released = await api.delete(f"/v1/holds/{hold['id']}", headers=desk.tenant.headers())

    assert released.status_code == 204
    assert len(await offers(desk)) == 1


# --- T-P7-03 -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("day", "window"),
    [(TUESDAY, timedelta(minutes=30)), (NEXT_TUESDAY, timedelta(minutes=240))],
    ids=["near", "far"],
)
async def test_T_P7_03_waitlist_first_holds_the_slot_for_the_offer_window(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock, day: Any, window: timedelta
) -> None:
    await joined(api, desk, **{"to": local(NEXT_TUESDAY, 12).isoformat()})

    await freed(api, desk, day=day)

    [hold] = await waitlist_holds(desk)
    assert (hold.status, hold.client_id) == ("held", None)
    assert hold.hold_expires_at == clock.now() + window
    assert hold.period.lower == utc(local(day, 9, 30).isoformat())
    [offer] = await offers(desk)
    assert (offer.hold_id, offer.offered_at, offer.expires_at) == (
        hold.id,
        clock.now(),
        clock.now() + window,
    )
    slots = await api.get(
        "/v1/availability",
        params={
            "service_id": str(desk.service_id),
            "from": local(day, 9).isoformat(),
            "to": local(day, 10).isoformat(),
        },
        headers=desk.tenant.headers(),
    )
    assert local(day, 9, 30).isoformat() not in [s["start"] for s in slots.json()["slots"]]


@pytest.mark.parametrize(
    ("near_minutes", "expires"),
    [(30, local(TUESDAY, 9, 45)), (600, local(TUESDAY, 11, 30))],
    ids=["window", "capped"],
)
async def test_T_P7_03_the_offer_window_ends_at_the_latest_at_the_slot_start(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock, near_minutes: int, expires: Any
) -> None:
    await set_waitlist_policy(desk, offer_window_near_minutes=near_minutes)
    await joined(api, desk)
    appointment_id = await desk.booked(local(TUESDAY, 11, 30))
    clock.set(local(TUESDAY, 9, 15))  # 135 minutes before the start: still bookable

    await cancel(api, desk, appointment_id)

    [offer] = await offers(desk)
    assert offer.expires_at == utc(expires.isoformat())
    [hold] = await waitlist_holds(desk)
    assert hold.hold_expires_at == offer.expires_at


async def test_T_P7_03_without_waitlist_first_no_hold_is_made(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    await set_waitlist_policy(desk, waitlist_first=False)
    await joined(api, desk)

    await freed(api, desk)

    assert await waitlist_holds(desk) == []
    [offer] = await offers(desk)
    assert offer.hold_id is None
    assert offer.resource_id == desk.resource_id


async def test_T_P7_03_no_matching_entry_makes_no_hold(api: httpx.AsyncClient, desk: Desk) -> None:
    await freed(api, desk)

    assert await waitlist_holds(desk) == []


# --- T-P7-04 -------------------------------------------------------------------------------


async def seven_entries(api: httpx.AsyncClient, desk: Desk, clock: FakeClock) -> None:
    for i in range(7):
        await joined(api, desk, phone(i))
        clock.advance(timedelta(minutes=1))


@pytest.mark.parametrize(
    ("policy", "expected"),
    [
        ({"offer_mode": "sequential"}, [0]),
        ({"offer_mode": "batch", "batch_size": 3}, [0, 1, 2]),
        ({"offer_mode": "batch"}, [0, 1, 2, 3, 4]),  # batch_size 5 by default
        ({"offer_mode": "broadcast"}, [0, 1, 2, 3, 4, 5, 6]),
        ({"offer_mode": "batch", "batch_size": 2, "priority": "most_recent"}, [6, 5]),
        ({"offer_mode": "sequential", "priority": "most_recent"}, [6]),
    ],
)
async def test_T_P7_04_offer_modes_in_priority_order(
    api: httpx.AsyncClient,
    desk: Desk,
    clock: FakeClock,
    policy: dict[str, Any],
    expected: list[int],
) -> None:
    await set_waitlist_policy(desk, **policy)
    await seven_entries(api, desk, clock)

    await freed(api, desk)

    found = await offers(desk)
    assert sorted((o.phone for o in found), key=[phone(i) for i in expected].index) == [
        phone(i) for i in expected
    ]
    assert len({o.hold_id for o in found}) == 1
    sent = await desk.conn.scalars(
        text(
            "SELECT recipient FROM notifications WHERE template_key = 'waitlist_offer' "
            "ORDER BY created_at, recipient"
        )
    )
    assert sorted(sent) == sorted(phone(i) for i in expected)


async def test_T_P7_04_a_service_override_of_the_policy_applies(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    company_policy = await desk.conn.scalar(
        text("SELECT waitlist_policy FROM companies WHERE id = :c"), {"c": desk.tenant.company_id}
    )
    await desk.set_service(waitlist_policy=json.dumps(company_policy | {"offer_mode": "broadcast"}))
    await seven_entries(api, desk, clock)

    await freed(api, desk)

    assert len(await offers(desk)) == 7


async def test_T_P7_04_offer_sent_webhook_per_offer(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    from tests.api.staff import subscribe

    await subscribe(desk, "waitlist.offer_sent")
    await set_waitlist_policy(desk, batch_size=2)
    await seven_entries(api, desk, clock)

    await freed(api, desk)

    payloads = await desk.conn.scalars(
        text("SELECT payload FROM webhook_deliveries WHERE event_type = 'waitlist.offer_sent'")
    )
    data = [p["data"] for p in payloads]
    assert len(data) == 2
    assert {d["status"] for d in data} == {"open"}
    assert set(data[0]) == {
        *("id", "entry_id", "client_id", "service_id", "resource_id"),
        *("start", "end", "time_zone", "status", "expires_at"),
    }
    assert data[0]["start"] == local(TUESDAY, 9, 30).isoformat()


# --- T-P7-05 -------------------------------------------------------------------------------


async def three_offers(api: httpx.AsyncClient, desk: Desk, clock: FakeClock) -> list[Any]:
    """Clients 0, 1, 2 (in joining order) are offered the Tuesday 09:30 slot."""
    await set_waitlist_policy(desk, batch_size=3)
    for i in range(3):
        await joined(api, desk, phone(i), party_size=1, booking_data={"note": f"n{i}"})
        clock.advance(timedelta(minutes=1))
    await freed(api, desk)
    return sorted(await offers(desk), key=lambda o: o.phone)


async def accept(api: httpx.AsyncClient, desk: Desk, offer_id: Any) -> httpx.Response:
    key = await desk.tenant.api_key(("booking",))
    return await api.post(
        f"/v1/waitlist-offers/{offer_id}/accept", headers={"Authorization": f"Bearer {key}"}
    )


async def decline(api: httpx.AsyncClient, desk: Desk, offer_id: Any) -> httpx.Response:
    key = await desk.tenant.api_key(("booking",))
    return await api.post(
        f"/v1/waitlist-offers/{offer_id}/decline", headers={"Authorization": f"Bearer {key}"}
    )


async def test_T_P7_05_first_accept_books_the_slot_for_that_client(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    from tests.api.staff import subscribe, webhook_types

    await subscribe(desk, "waitlist.offer_accepted", "appointment.booked")
    first, second, third = await three_offers(api, desk, clock)
    [hold] = await waitlist_holds(desk)

    response = await accept(api, desk, first.id)

    assert response.status_code == 200, response.text
    body = response.json()
    entry = await desk.conn.execute(
        text("SELECT * FROM waitlist_entries WHERE id = :e"), {"e": first.entry_id}
    )
    entry = entry.one()
    assert body["id"] == str(hold.id)
    assert body["status"] == "booked"
    assert body["client_id"] == str(entry.client_id)
    assert body["booking_data"] == {"note": "n0"}
    assert body["party_size"] == 1
    assert body["start"] == local(TUESDAY, 9, 30).isoformat()
    assert body["fee"] == {"amount": "150.00", "currency": "RON", "kind": "price"}
    assert (entry.status, entry.fulfilled_appointment_id) == ("fulfilled", hold.id)
    after = {o.phone: o for o in await offers(desk)}
    assert after[first.phone].status == "accepted"
    assert after[first.phone].responded_at == clock.now()
    assert (after[second.phone].status, after[second.phone].entry_status) == ("taken", "waiting")
    assert (after[third.phone].status, after[third.phone].entry_status) == ("taken", "waiting")
    told = await desk.conn.scalars(
        text("SELECT recipient FROM notifications WHERE template_key = 'waitlist_offer_taken'")
    )
    assert sorted(told) == [second.phone, third.phone]
    confirmed = await desk.conn.scalars(
        text("SELECT recipient FROM notifications WHERE template_key = 'booking_confirmed'")
    )
    assert list(confirmed) == [first.phone]
    reminders = await desk.conn.scalar(
        text("SELECT count(*) FROM reminders WHERE appointment_id = :a"), {"a": hold.id}
    )
    assert reminders == 1  # 1440 min before is already past; 120 min before is not
    assert await webhook_types(desk) == ["appointment.booked", "waitlist.offer_accepted"]
    actor = await desk.conn.scalar(
        text(
            "SELECT actor_type || ':' || actor_id FROM appointment_events "
            "WHERE appointment_id = :a AND to_status = 'booked'"
        ),
        {"a": hold.id},
    )
    assert actor == f"client:{entry.client_id}"


async def test_T_P7_05_closed_offers_cannot_be_accepted(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    first, second, _ = await three_offers(api, desk, clock)
    assert (await accept(api, desk, first.id)).status_code == 200

    taken = await accept(api, desk, second.id)
    again = await accept(api, desk, first.id)
    decline_accepted = await decline(api, desk, first.id)
    decline_taken = await decline(api, desk, second.id)
    unknown = await accept(api, desk, uuid.uuid4())

    assert (taken.status_code, taken.json()["code"]) == (409, "offer_taken")
    assert (again.status_code, again.json()["code"]) == (409, "invalid_transition")
    assert decline_accepted.json()["code"] == "invalid_transition"
    assert decline_taken.json()["code"] == "offer_taken"
    assert unknown.status_code == 404


async def test_T_P7_05_an_expired_offer_cannot_be_accepted(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    first, _, _ = await three_offers(api, desk, clock)
    clock.set(first.expires_at)

    response = await accept(api, desk, first.id)

    assert (response.status_code, response.json()["code"]) == (409, "offer_expired")


async def test_T_P7_05_booking_rules_apply_at_accept(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    first, _, _ = await three_offers(api, desk, clock)
    client_id = await desk.conn.scalar(
        text("SELECT client_id FROM waitlist_entries WHERE id = :e"), {"e": first.entry_id}
    )
    await desk.booked(local(TUESDAY, 10), client_id=client_id)
    await desk.booked(local(TUESDAY, 10, 30), client_id=client_id)

    response = await accept(api, desk, first.id)

    assert (response.status_code, response.json()["code"]) == (422, "client_limit")
    assert {o.status for o in await offers(desk)} == {"open"}


async def test_T_P7_05_without_waitlist_first_accept_books_a_still_free_slot(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    await set_waitlist_policy(desk, waitlist_first=False)
    first, second, _ = await three_offers(api, desk, clock)

    response = await accept(api, desk, first.id)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "booked"
    assert (await accept(api, desk, second.id)).json()["code"] == "offer_taken"


async def test_T_P7_05_without_waitlist_first_a_slot_taken_publicly_is_offer_taken(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    await set_waitlist_policy(desk, waitlist_first=False)
    first, _, _ = await three_offers(api, desk, clock)
    await desk.booked(local(TUESDAY, 9, 30))

    response = await accept(api, desk, first.id)

    assert (response.status_code, response.json()["code"]) == (409, "offer_taken")
    assert {o.status for o in await offers(desk)} == {"open"}


# --- T-P7-07 -------------------------------------------------------------------------------


async def entries_in_order(api: httpx.AsyncClient, desk: Desk, clock: FakeClock, n: int) -> None:
    for i in range(n):
        await joined(api, desk, phone(i))
        clock.advance(timedelta(minutes=1))


def by_phone(found: list[Any]) -> dict[str, Any]:
    return {o.phone: o for o in found}


async def slot_is_public(api: httpx.AsyncClient, desk: Desk) -> bool:
    response = await api.get(
        "/v1/availability",
        params={
            "service_id": str(desk.service_id),
            "from": local(TUESDAY, 9).isoformat(),
            "to": local(TUESDAY, 10).isoformat(),
        },
        headers=desk.tenant.headers(),
    )
    return local(TUESDAY, 9, 30).isoformat() in [s["start"] for s in response.json()["slots"]]


async def test_T_P7_07_sequential_declines_and_timeouts_move_down_the_list(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock, worker: Any
) -> None:
    from tests.api.staff import subscribe, webhook_types

    await subscribe(desk, "waitlist.offer_expired")
    await set_waitlist_policy(desk, offer_mode="sequential")
    await entries_in_order(api, desk, clock, 3)
    await freed(api, desk)
    [first] = await offers(desk)
    assert first.phone == phone(0)

    clock.advance(timedelta(minutes=5))
    declined = await decline(api, desk, first.id)

    assert declined.status_code == 200, declined.text
    assert declined.json()["status"] == "declined"
    found = by_phone(await offers(desk))
    assert (found[phone(0)].status, found[phone(0)].entry_status) == ("declined", "waiting")
    second = found[phone(1)]
    assert (second.status, second.offered_at) == ("open", clock.now())
    assert second.expires_at == clock.now() + timedelta(minutes=30)
    [hold] = await waitlist_holds(desk)
    assert (hold.status, hold.hold_expires_at) == ("held", second.expires_at)

    clock.set(second.expires_at)
    counts = await worker.run_once()

    assert counts["waitlist_offers"] == 1
    found = by_phone(await offers(desk))
    assert (found[phone(1)].status, found[phone(1)].entry_status) == ("expired", "waiting")
    assert found[phone(2)].status == "open"
    assert (await waitlist_holds(desk))[0].status == "held"
    assert await webhook_types(desk) == ["waitlist.offer_expired"]

    await decline(api, desk, found[phone(2)].id)

    assert len(await offers(desk)) == 3  # nobody is offered the same slot twice
    [released] = await waitlist_holds(desk)
    assert released.status == "expired"
    assert await slot_is_public(api, desk)


async def test_T_P7_07_a_batch_waits_for_all_its_offers_before_the_next_batch(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    await set_waitlist_policy(desk, batch_size=2)
    await entries_in_order(api, desk, clock, 3)
    await freed(api, desk)
    found = by_phone(await offers(desk))

    await decline(api, desk, found[phone(0)].id)
    assert len(await offers(desk)) == 2

    await decline(api, desk, found[phone(1)].id)
    found = by_phone(await offers(desk))
    assert found[phone(2)].status == "open"


async def test_T_P7_07_declining_twice_is_a_no_op(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    await entries_in_order(api, desk, clock, 1)
    await freed(api, desk)
    [offer] = await offers(desk)

    first = await decline(api, desk, offer.id)
    again = await decline(api, desk, offer.id)

    assert (first.status_code, again.status_code) == (200, 200)
    assert again.json() == first.json()


async def test_T_P7_07_withdrawing_an_offered_entry_declines_its_offer(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    await set_waitlist_policy(desk, offer_mode="sequential")
    await entries_in_order(api, desk, clock, 2)
    await freed(api, desk)
    [offer] = await offers(desk)

    left = await api.delete(f"/v1/waitlist-entries/{offer.entry_id}", headers=desk.tenant.headers())

    assert left.status_code == 204
    found = by_phone(await offers(desk))
    assert (found[phone(0)].status, found[phone(0)].entry_status) == ("declined", "withdrawn")
    assert found[phone(1)].status == "open"


async def test_T_P7_07_without_waitlist_first_the_next_round_needs_a_free_slot(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    await set_waitlist_policy(desk, offer_mode="sequential", waitlist_first=False)
    await entries_in_order(api, desk, clock, 3)
    await freed(api, desk)
    [first] = await offers(desk)

    await decline(api, desk, first.id)
    second = by_phone(await offers(desk))[phone(1)]
    assert (second.status, second.hold_id) == ("open", None)

    await desk.booked(local(TUESDAY, 9, 30))  # booked publicly meanwhile
    await decline(api, desk, second.id)

    assert len(await offers(desk)) == 2


async def test_T_P7_07_the_hold_job_leaves_a_waitlist_hold_with_open_offers_alone(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock, worker: Any
) -> None:
    await set_waitlist_policy(desk, offer_mode="sequential")
    await entries_in_order(api, desk, clock, 2)
    await freed(api, desk)
    [first] = await offers(desk)
    clock.set(first.expires_at)

    counts = await worker.run_once()

    assert counts["holds"] == 0
    found = by_phone(await offers(desk))
    assert found[phone(1)].status == "open"
    [hold] = await waitlist_holds(desk)
    assert (hold.status, hold.hold_expires_at) == ("held", found[phone(1)].expires_at)


async def test_T_P7_07_a_hold_request_leaves_a_waitlist_hold_with_open_offers_alone(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock, worker: Any
) -> None:
    """Between an offer's deadline and the next worker pass the slot stays the waitlist's:
    a public hold must not expire the waitlist hold (Flow D 6: the next entry gets it)."""
    await set_waitlist_policy(desk, offer_mode="sequential")
    await entries_in_order(api, desk, clock, 2)
    await freed(api, desk)
    [first] = await offers(desk)
    clock.set(first.expires_at)

    assert not await slot_is_public(api, desk)
    response = await hold(
        api, desk, local(TUESDAY, 9, 30), client={"phone": phone(9), "name": "Ion Pop"}
    )
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "slot_taken"
    assert (await waitlist_holds(desk))[0].status == "held"

    await worker.run_once()

    found = by_phone(await offers(desk))
    assert (found[phone(0)].status, found[phone(1)].status) == ("expired", "open")
    [kept] = await waitlist_holds(desk)
    assert (kept.status, kept.hold_expires_at) == ("held", found[phone(1)].expires_at)


# --- T-P7-08 -------------------------------------------------------------------------------


async def test_T_P7_08_at_most_max_offers_per_entry_per_local_day(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    await desk.conn.execute(  # no quiet hours: the day boundary alone decides
        text("UPDATE companies SET quiet_hours_end = quiet_hours_start WHERE id = :c"),
        {"c": desk.tenant.company_id},
    )
    entry_id = await joined(api, desk, **{"to": local(NEXT_TUESDAY, 12).isoformat()})
    await freed(api, desk, 9, 30)
    [first] = await offers(desk)
    await decline(api, desk, first.id)

    await freed(api, desk, 10, 30)  # same local day: the entry had its one offer
    assert len(await offers(desk)) == 1

    await set_waitlist_policy(desk, max_offers_per_entry_per_day=2)
    await freed(api, desk, 11, 0)
    assert len(await offers(desk)) == 2
    [second] = [o for o in await offers(desk) if o.status == "open"]
    await decline(api, desk, second.id)

    await set_waitlist_policy(desk, max_offers_per_entry_per_day=1)
    clock.set(local(TUESDAY.replace(day=2), 23, 59))  # Monday 23:59 local
    await freed(api, desk, 11, 30, day=NEXT_TUESDAY)
    assert len(await offers(desk)) == 2
    clock.set(local(TUESDAY, 0, 0))  # Tuesday: a new local day
    await freed(api, desk, 10, 0, day=NEXT_TUESDAY)

    found = await offers(desk)
    assert len(found) == 3
    assert {o.entry_id for o in found} == {uuid.UUID(entry_id)}


# --- T-P7-09 -------------------------------------------------------------------------------


async def test_T_P7_09_an_entry_expires_at_the_end_of_its_range_and_the_client_is_told(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock, worker: Any, messaging: FakeMessaging
) -> None:
    waiting = await joined(api, desk, phone(1))
    left = await joined(api, desk, phone(2))
    await api.delete(f"/v1/waitlist-entries/{left}", headers=desk.tenant.headers())
    later = await joined(api, desk, phone(3), **{"to": local(TUESDAY, 12, 30).isoformat()})

    clock.set(local(TUESDAY, 11, 59))
    assert (await worker.run_once())["waitlist_entries"] == 0

    clock.set(local(TUESDAY, 12))
    counts = await worker.run_once()

    assert counts["waitlist_entries"] == 1
    statuses = dict(
        (await desk.conn.execute(text("SELECT id::text, status FROM waitlist_entries"))).all()
    )
    assert statuses == {waiting: "expired", left: "withdrawn", later: "waiting"}
    expired = [m for m in messaging.sent if m.to == phone(1) and "ended" in m.text]
    assert len(expired) == 1
    assert "2026-03-03 12:00" in expired[0].text


# --- T-P7-10 -------------------------------------------------------------------------------


async def test_T_P7_10_entries_without_consent_are_skipped(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    await set_waitlist_policy(desk, offer_mode="sequential")
    silent = await joined(api, desk, phone(0), consents=[])
    clock.advance(timedelta(minutes=1))
    await joined(api, desk, phone(1))

    await freed(api, desk)

    [offer] = await offers(desk)
    assert offer.phone == phone(1)
    status = await desk.conn.scalar(
        text("SELECT status FROM waitlist_entries WHERE id = :e"), {"e": silent}
    )
    assert status == "waiting"


async def test_T_P7_10_nobody_reachable_means_no_hold(api: httpx.AsyncClient, desk: Desk) -> None:
    await joined(api, desk, consents=[])

    await freed(api, desk)

    assert await offers(desk) == []
    assert await waitlist_holds(desk) == []


async def test_T_P7_10_offers_found_in_quiet_hours_go_out_when_they_end(
    api: httpx.AsyncClient,
    desk: Desk,
    clock: FakeClock,
    worker: Any,
    messaging: FakeMessaging,
) -> None:
    await joined(api, desk)
    appointment_id = await desk.booked(local(TUESDAY, 11, 30))
    clock.set(local(TUESDAY.replace(day=2), 22))  # Monday 22:00 local: quiet hours

    await cancel(api, desk, appointment_id)

    [offer] = await offers(desk)
    morning = utc(local(TUESDAY, 8).isoformat())  # quiet hours end at 08:00
    assert offer.offered_at == morning
    assert offer.expires_at == morning + timedelta(minutes=30)
    [hold] = await waitlist_holds(desk)
    assert hold.hold_expires_at == offer.expires_at
    send_after = await desk.conn.scalar(
        text("SELECT send_after FROM notifications WHERE template_key = 'waitlist_offer'")
    )
    assert send_after == morning

    def offers_sent() -> int:
        return len([m for m in messaging.sent if "is free" in m.text])

    clock.set(local(TUESDAY, 7, 59))
    await worker.run_once()
    assert offers_sent() == 0

    clock.set(local(TUESDAY, 8))
    await worker.run_once()
    assert offers_sent() == 1


async def test_T_P7_10_quiet_hours_ending_after_the_start_leave_the_slot_public(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    await desk.conn.execute(
        text("UPDATE companies SET quiet_hours_end = '11:00' WHERE id = :c"),
        {"c": desk.tenant.company_id},
    )
    await joined(api, desk)
    appointment_id = await desk.booked(local(TUESDAY, 9, 30))
    clock.set(local(TUESDAY.replace(day=2), 22))

    await cancel(api, desk, appointment_id)

    assert await offers(desk) == []
    assert await waitlist_holds(desk) == []
    assert await slot_is_public(api, desk)


async def test_T_P7_10_a_next_round_in_quiet_hours_waits_for_their_end(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    await set_waitlist_policy(desk, offer_mode="sequential")
    await entries_in_order(api, desk, clock, 2)
    appointment_id = await desk.booked(local(TUESDAY, 11, 30))
    clock.set(local(TUESDAY.replace(day=2), 20, 50))
    await cancel(api, desk, appointment_id)
    [first] = await offers(desk)

    clock.set(local(TUESDAY.replace(day=2), 21, 5))
    await decline(api, desk, first.id)

    second = by_phone(await offers(desk))[phone(1)]
    assert second.offered_at == utc(local(TUESDAY, 8).isoformat())
