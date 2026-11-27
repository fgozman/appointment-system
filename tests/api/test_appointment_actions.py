"""Reading and changing appointments (SPEC 10.2 Booking; BR-07, BR-11, Flow C;
Phase 4 T-P4-11 .. T-P4-18)."""

import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from tests.api.booking import PHONE, TUESDAY, Desk, commit, desk, held, hold, local
from tests.fakes.clock import FakeClock
from tests.fakes.messaging import FakeMessaging
from tests.fakes.waitlist import RecordingWaitlist
from tests.integration import factories

__all__ = ["desk"]

OTHER_PHONE = "+40731234567"


async def client_token(
    api: httpx.AsyncClient, desk: Desk, messaging: FakeMessaging, phone: str = PHONE
) -> str:
    headers = desk.tenant.headers()
    body = {"channel": "sms", "phone": phone}
    verification = (await api.post("/v1/client-verifications", json=body, headers=headers)).json()
    found = re.search(r"\b(\d{6})\b", messaging.sent[-1].text)
    assert found
    checked = await api.post(
        f"/v1/client-verifications/{verification['id']}/check",
        json={"code": found.group(1)},
        headers=headers,
    )
    assert checked.status_code == 200, checked.text
    token: str = checked.json()["client_token"]
    return token


async def book(
    api: httpx.AsyncClient, desk: Desk, hh: int = 9, mm: int = 30, phone: str = PHONE
) -> dict[str, object]:
    hold_id = await held(api, desk, local(TUESDAY, hh, mm), client={"phone": phone})
    response = await commit(api, desk, hold_id)
    assert response.status_code == 201, response.text
    body: dict[str, object] = response.json()
    return body


@dataclass
class Actors:
    """Credentials: a booking-only API key, a staff user, and two clients' tokens.
    `renew()` mints new client tokens after the clock moved."""

    api: httpx.AsyncClient
    desk: Desk
    messaging: FakeMessaging
    booking: dict[str, str]
    staff_sub: str
    client: str = ""
    other_client: str = ""

    @property
    def staff(self) -> dict[str, str]:
        return self.desk.tenant.headers(("staff",), sub=self.staff_sub)  # fresh JWT

    def as_client(self, token: str | None = None) -> dict[str, str]:
        return self.booking | {"X-Client-Token": token or self.client}

    async def renew(self) -> None:
        self.client = await client_token(self.api, self.desk, self.messaging)
        self.other_client = await client_token(self.api, self.desk, self.messaging, OTHER_PHONE)


@pytest.fixture
async def actors(api: httpx.AsyncClient, desk: Desk, messaging: FakeMessaging) -> Actors:
    await book(api, desk, 11, 30, phone=OTHER_PHONE)  # creates the other client
    await book(api, desk, 11, 0)  # creates the client
    key = await desk.tenant.api_key(("booking",))
    actors = Actors(
        api=api,
        desk=desk,
        messaging=messaging,
        booking={"Authorization": f"Bearer {key}"},
        staff_sub=await desk.tenant.add_user(("staff",)),
    )
    await actors.renew()
    return actors


# --- T-P4-11 -------------------------------------------------------------------------------


async def test_T_P4_11_client_reads_own_appointment_by_id_and_reference(
    api: httpx.AsyncClient, desk: Desk, actors: Actors
) -> None:
    appointment = await book(api, desk)

    by_id = await api.get(f"/v1/appointments/{appointment['id']}", headers=actors.as_client())
    by_code = await api.get(
        f"/v1/appointments/by-reference/{appointment['reference_code']}",
        headers=actors.as_client(),
    )

    assert by_id.status_code == 200, by_id.text
    assert by_id.json() == appointment
    assert by_code.status_code == 200, by_code.text
    assert by_code.json() == appointment


async def test_T_P4_11_another_clients_token_gets_404(
    api: httpx.AsyncClient, desk: Desk, actors: Actors
) -> None:
    appointment = await book(api, desk)
    headers = actors.as_client(actors.other_client)

    for path in (
        f"/v1/appointments/{appointment['id']}",
        f"/v1/appointments/by-reference/{appointment['reference_code']}",
    ):
        response = await api.get(path, headers=headers)
        assert response.status_code == 404, response.text
        assert response.json()["code"] == "not_found"


@pytest.mark.parametrize("token", [None, "ctk_unknown", "not-a-token"])
async def test_T_P4_11_booking_scope_without_a_valid_client_token_is_401(
    api: httpx.AsyncClient, desk: Desk, actors: Actors, token: str | None
) -> None:
    appointment = await book(api, desk)
    headers = actors.booking | ({"X-Client-Token": token} if token else {})

    response = await api.get(f"/v1/appointments/{appointment['id']}", headers=headers)

    assert response.status_code == 401, response.text
    assert response.json()["code"] == "unauthorized"


async def test_T_P4_11_expired_client_token_is_401(
    api: httpx.AsyncClient, desk: Desk, actors: Actors, clock: FakeClock
) -> None:
    appointment = await book(api, desk)
    clock.advance(timedelta(minutes=60))

    response = await api.get(f"/v1/appointments/{appointment['id']}", headers=actors.as_client())

    assert response.status_code == 401


async def test_T_P4_11_staff_read_without_client_token(
    api: httpx.AsyncClient, desk: Desk, actors: Actors
) -> None:
    appointment = await book(api, desk)

    response = await api.get(f"/v1/appointments/{appointment['id']}", headers=actors.staff)

    assert response.status_code == 200, response.text
    assert response.json()["reference_code"] == appointment["reference_code"]


# --- T-P4-12 -------------------------------------------------------------------------------


async def act(
    api: httpx.AsyncClient,
    appointment: dict[str, object],
    action: str,
    headers: dict[str, str],
    if_match: str | None = None,
    **body: object,
) -> httpx.Response:
    extra = {"If-Match": if_match} if if_match is not None else {}
    return await api.post(
        f"/v1/appointments/{appointment['id']}/{action}",
        headers=headers | extra,
        json=body or None,
    )


async def test_T_P4_12_confirm_booked_becomes_confirmed(
    api: httpx.AsyncClient, desk: Desk, actors: Actors, clock: FakeClock
) -> None:
    appointment = await book(api, desk)

    response = await act(api, appointment, "confirm", actors.as_client(), if_match='"2"')

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "confirmed"
    assert body["version"] == 3
    assert body["confirmed_at"] == "2026-03-02T11:00:00+02:00"
    assert (await desk.row(str(appointment["id"]))).confirmed_at == clock.now()


async def test_T_P4_12_confirm_cancelled_is_409_invalid_transition(
    api: httpx.AsyncClient, desk: Desk, actors: Actors
) -> None:
    appointment = await book(api, desk)
    await desk.conn.execute(
        text(
            "UPDATE appointments SET status = 'cancelled', cancel_reason = 'staff_request' "
            "WHERE id = :id"
        ),
        {"id": appointment["id"]},
    )

    response = await act(api, appointment, "confirm", actors.as_client())

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "invalid_transition"


async def test_T_P4_12_stale_if_match_is_412(
    api: httpx.AsyncClient, desk: Desk, actors: Actors
) -> None:
    appointment = await book(api, desk)  # version 2

    for stale in ("1", '"3"'):
        response = await act(api, appointment, "confirm", actors.as_client(), if_match=stale)
        assert response.status_code == 412, response.text
        assert response.json()["code"] == "version_mismatch"
    assert (await desk.row(str(appointment["id"]))).status == "booked"


async def test_T_P4_12_malformed_if_match_is_422(
    api: httpx.AsyncClient, desk: Desk, actors: Actors
) -> None:
    appointment = await book(api, desk)

    response = await act(api, appointment, "confirm", actors.as_client(), if_match="v2")

    assert response.status_code == 422
    assert response.json()["code"] == "invalid_request"


async def test_T_P4_12_confirm_other_clients_appointment_is_404(
    api: httpx.AsyncClient, desk: Desk, actors: Actors
) -> None:
    appointment = await book(api, desk)

    response = await act(api, appointment, "confirm", actors.as_client(actors.other_client))

    assert response.status_code == 404


# --- T-P4-13 / T-P4-14 ---------------------------------------------------------------------

CUTOFF = local(TUESDAY, 9, 30) - timedelta(minutes=120)  # default cancellation cutoff


async def add_reminders(desk: Desk, appointment_id: object) -> None:
    """Replaces the reminders booking scheduled (Phase 5) with a known set."""
    await desk.conn.execute(
        text("DELETE FROM reminders WHERE appointment_id = :a"), {"a": appointment_id}
    )
    for offset, status in ((1440, "sent"), (120, "pending"), (60, "pending")):
        await desk.conn.execute(
            text(
                "INSERT INTO reminders (company_id, appointment_id, offset_minutes, send_at, "
                "status) VALUES (:c, :a, :o, :s, :st)"
            ),
            {
                "c": desk.tenant.company_id,
                "a": appointment_id,
                "o": offset,
                "s": local(TUESDAY, 9, 30) - timedelta(minutes=offset),
                "st": status,
            },
        )


async def reminder_statuses(desk: Desk, appointment_id: object) -> list[str]:
    rows = await desk.conn.execute(
        text("SELECT status FROM reminders WHERE appointment_id = :a ORDER BY offset_minutes"),
        {"a": appointment_id},
    )
    return [str(r) for r in rows.scalars()]


async def inbox_items(desk: Desk) -> list[Any]:
    rows = await desk.conn.execute(text("SELECT * FROM inbox_items ORDER BY created_at"))
    return list(rows)


async def test_T_P4_13_client_cancel_until_cutoff(
    api: httpx.AsyncClient,
    desk: Desk,
    actors: Actors,
    clock: FakeClock,
    waitlist: RecordingWaitlist,
) -> None:
    appointment = await book(api, desk)
    await add_reminders(desk, appointment["id"])
    clock.set(CUTOFF)  # still allowed at exactly the cutoff
    await actors.renew()

    response = await act(api, appointment, "cancel", actors.as_client())

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["cancel_reason"]) == ("cancelled", "client_request")
    assert body["cancelled_at"] == CUTOFF.isoformat()
    assert await reminder_statuses(desk, appointment["id"]) == ["cancelled", "cancelled", "sent"]
    assert [str(a["id"]) for a in waitlist.freed] == [appointment["id"]]
    assert await inbox_items(desk) == []


async def test_T_P4_13_client_cancel_after_cutoff_is_422_with_inbox_item(
    api: httpx.AsyncClient,
    desk: Desk,
    actors: Actors,
    clock: FakeClock,
    waitlist: RecordingWaitlist,
) -> None:
    appointment = await book(api, desk)
    await add_reminders(desk, appointment["id"])
    clock.set(CUTOFF + timedelta(seconds=1))
    await actors.renew()

    response = await act(api, appointment, "cancel", actors.as_client())

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "past_cutoff"
    row = await desk.row(str(appointment["id"]))
    assert (row.status, row.version) == ("booked", 2)
    assert await reminder_statuses(desk, appointment["id"]) == ["pending", "pending", "sent"]
    assert waitlist.freed == []
    [item] = await inbox_items(desk)
    assert (item.kind, item.status) == ("past_cutoff", "open")
    assert str(item.appointment_id) == appointment["id"]
    assert str(item.client_id) == appointment["client_id"]
    assert appointment["reference_code"] in item.summary
    assert PHONE not in item.summary


async def test_T_P4_13_service_cutoff_override_applies(
    api: httpx.AsyncClient, desk: Desk, actors: Actors, clock: FakeClock
) -> None:
    await desk.set_service(cancellation_cutoff_minutes=0)
    appointment = await book(api, desk)
    clock.set(local(TUESDAY, 9, 29))
    await actors.renew()

    response = await act(api, appointment, "cancel", actors.as_client())

    assert response.status_code == 200, response.text


async def test_T_P4_14_staff_cancel_after_cutoff_is_allowed(
    api: httpx.AsyncClient,
    desk: Desk,
    actors: Actors,
    clock: FakeClock,
    waitlist: RecordingWaitlist,
) -> None:
    appointment = await book(api, desk)
    clock.set(local(TUESDAY, 9, 29))

    response = await act(api, appointment, "cancel", actors.staff)

    assert response.status_code == 200, response.text
    assert response.json()["cancel_reason"] == "staff_request"
    assert await inbox_items(desk) == []
    assert len(waitlist.freed) == 1


async def test_T_P4_14_cancel_of_a_hold_is_invalid_transition(
    api: httpx.AsyncClient, desk: Desk, actors: Actors
) -> None:
    hold_id = await held(api, desk, local(TUESDAY, 10))

    response = await act(api, {"id": hold_id}, "cancel", actors.staff)

    assert response.status_code == 409
    assert response.json()["code"] == "invalid_transition"


# --- T-P4-15 -------------------------------------------------------------------------------


async def reschedule(
    api: httpx.AsyncClient,
    appointment: dict[str, object],
    hold_id: str,
    headers: dict[str, str],
    if_match: str | None = None,
) -> httpx.Response:
    return await act(api, appointment, "reschedule", headers, if_match, hold_id=hold_id)


async def test_T_P4_15_reschedule_books_new_and_cancels_old_together(
    api: httpx.AsyncClient,
    desk: Desk,
    actors: Actors,
    clock: FakeClock,
    waitlist: RecordingWaitlist,
) -> None:
    hold_id = await held(api, desk, local(TUESDAY, 9, 30))
    old = (await commit(api, desk, hold_id, booking_data={"note": "first visit"})).json()
    await add_reminders(desk, old["id"])
    new_hold = await held(api, desk, local(TUESDAY, 10, 30))

    response = await reschedule(api, old, new_hold, actors.as_client(), if_match="2")

    assert response.status_code == 200, response.text
    new = response.json()
    assert new["id"] == new_hold
    assert (new["status"], new["rescheduled_from_id"]) == ("booked", old["id"])
    assert new["start"] == "2026-03-03T10:30:00+02:00"
    assert new["booking_data"] == {"note": "first visit"}
    assert new["fee"] == old["fee"]
    previous = await desk.row(str(old["id"]))
    assert (previous.status, previous.cancel_reason) == ("cancelled", "rescheduled")
    assert previous.cancelled_at == clock.now()
    assert await reminder_statuses(desk, old["id"]) == ["cancelled", "cancelled", "sent"]
    assert [str(a["id"]) for a in waitlist.freed] == [old["id"]]


async def assert_untouched(desk: Desk, old: dict[str, object], new_hold: str) -> None:
    previous = await desk.row(str(old["id"]))
    assert (previous.status, previous.version, previous.cancel_reason) == ("booked", 2, None)
    assert (await desk.row(new_hold)).status == "held"


async def test_T_P4_15_expired_new_hold_leaves_old_untouched(
    api: httpx.AsyncClient, desk: Desk, actors: Actors, clock: FakeClock
) -> None:
    old = await book(api, desk)
    new_hold = await held(api, desk, local(TUESDAY, 10, 30))
    clock.advance(timedelta(minutes=5))

    response = await reschedule(api, old, new_hold, actors.as_client())

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "hold_expired"
    await assert_untouched(desk, old, new_hold)


async def test_T_P4_15_failure_mid_transaction_rolls_everything_back(
    api: httpx.AsyncClient, desk: Desk, actors: Actors, waitlist: RecordingWaitlist
) -> None:
    old = await book(api, desk)
    new_hold = await held(api, desk, local(TUESDAY, 10, 30))
    waitlist.failing = True  # fails after both rows were written

    response = await reschedule(api, old, new_hold, actors.as_client())

    assert response.status_code == 500
    await assert_untouched(desk, old, new_hold)


async def test_T_P4_15_new_hold_must_be_same_client_and_service(
    api: httpx.AsyncClient, desk: Desk, actors: Actors
) -> None:
    old = await book(api, desk)
    others = await held(api, desk, local(TUESDAY, 10), client={"phone": OTHER_PHONE})
    other_service = await factories.create_service(desk.conn, desk.tenant.company_id, name="X")
    await factories.link_service_resource(
        desk.conn, desk.tenant.company_id, other_service, desk.resource_id
    )
    wrong_service = await held(api, desk, local(TUESDAY, 10, 30), service_id=str(other_service))

    for hold_id in (others, wrong_service):
        response = await reschedule(api, old, hold_id, actors.as_client())
        assert response.status_code == 422, response.text
        assert response.json()["code"] == "invalid_request"
        await assert_untouched(desk, old, hold_id)


async def test_T_P4_15_client_reschedule_after_cutoff_is_past_cutoff_staff_may(
    api: httpx.AsyncClient, desk: Desk, actors: Actors, clock: FakeClock
) -> None:
    old = await book(api, desk)
    clock.set(CUTOFF + timedelta(minutes=1))
    await actors.renew()
    new_hold = await held(api, desk, local(TUESDAY, 10, 30))

    response = await reschedule(api, old, new_hold, actors.as_client())
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "past_cutoff"
    [item] = await inbox_items(desk)
    assert item.kind == "past_cutoff"
    await assert_untouched(desk, old, new_hold)

    response = await reschedule(api, old, new_hold, actors.staff)
    assert response.status_code == 200, response.text
    assert response.json()["rescheduled_from_id"] == old["id"]


# --- T-P4-17 -------------------------------------------------------------------------------


async def events(desk: Desk, appointment_id: object) -> list[tuple[object, ...]]:
    rows = await desk.conn.execute(
        text(
            "SELECT from_status, to_status, actor_type, actor_id, channel "
            "FROM appointment_events WHERE appointment_id = :a ORDER BY created_at, id"
        ),
        {"a": appointment_id},
    )
    return [tuple(r) for r in rows]


async def test_T_P4_17_every_transition_is_audited_with_actor_and_channel(
    api: httpx.AsyncClient, desk: Desk, actors: Actors
) -> None:
    key_id = str(
        await desk.conn.scalar(text("SELECT id FROM api_keys WHERE 'booking' = ANY(scopes)"))
    )
    staff_id = str(
        await desk.conn.scalar(
            text("SELECT id FROM company_users WHERE idp_subject = :s"), {"s": actors.staff_sub}
        )
    )
    client_id = str(
        await desk.conn.scalar(text("SELECT id FROM clients WHERE phone_e164 = :p"), {"p": PHONE})
    )
    key, as_client = ("api_key", key_id, "api"), ("client", client_id, "api")
    staff = ("company_user", staff_id, "api")

    first = await hold(api, desk, local(TUESDAY, 9, 30), headers=actors.booking)
    appointment = (await commit(api, desk, first.json()["id"], headers=actors.booking)).json()
    assert (await act(api, appointment, "confirm", actors.as_client())).status_code == 200
    second = (await hold(api, desk, local(TUESDAY, 10), headers=actors.booking)).json()
    moved = await reschedule(api, appointment, second["id"], actors.as_client())
    assert moved.status_code == 200, moved.text
    assert (await act(api, moved.json(), "cancel", actors.staff)).status_code == 200
    released = (await hold(api, desk, local(TUESDAY, 10, 30), headers=actors.booking)).json()
    assert (
        await api.delete(f"/v1/holds/{released['id']}", headers=actors.booking)
    ).status_code == 204

    assert await events(desk, appointment["id"]) == [
        (None, "held", *key),
        ("held", "booked", *key),
        ("booked", "confirmed", *as_client),
        ("confirmed", "cancelled", *as_client),
    ]
    assert await events(desk, second["id"]) == [
        (None, "held", *key),
        ("held", "booked", *as_client),
        ("booked", "cancelled", *staff),
    ]
    assert await events(desk, released["id"]) == [(None, "held", *key), ("held", "expired", *key)]
