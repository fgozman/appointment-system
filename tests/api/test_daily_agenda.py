"""T-P5-18: at 18:00 company time the worker emails the company inbox the next day's
appointments with their confirmation status, once per day (SPEC 9 `daily_agenda`)."""

from datetime import timedelta

import httpx
from sqlalchemy import text

from appointments.worker.runner import Worker
from tests.api.booking import TUESDAY, Desk, desk, local
from tests.fakes.clock import FakeClock
from tests.fakes.email import FakeEmail

__all__ = ["desk"]
INBOX = "programari@clinica.example.eu"
MONDAY = TUESDAY - timedelta(days=1)
WEDNESDAY = TUESDAY + timedelta(days=1)


async def set_inbox(desk: Desk, inbox_email: str | None, status: str = "active") -> None:
    await desk.conn.execute(
        text(
            "UPDATE companies SET inbox_email = :e, status = CAST(:s AS company_status), "
            "suspended_at = CASE WHEN CAST(:s AS text) = 'suspended' THEN now() END "
            "WHERE id = :c"
        ),
        {"e": inbox_email, "s": status, "c": desk.tenant.company_id},
    )


async def test_T_P5_18_daily_agenda_lists_tomorrow_once(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, clock: FakeClock, email: FakeEmail
) -> None:
    await set_inbox(desk, INBOX)
    booked = await desk.booked(local(TUESDAY, 9, 30), reference_code="APT-AAAAA2")
    await desk.booked(local(TUESDAY, 10, 30), status="confirmed", reference_code="APT-AAAAA3")
    await desk.booked(
        local(TUESDAY, 11),
        status="cancelled",
        cancel_reason="staff_request",
        reference_code="APT-AAAAA4",
    )
    await desk.booked(local(WEDNESDAY, 9), reference_code="APT-AAAAA5")
    assert booked

    clock.set(local(MONDAY, 17, 59))
    await worker.run_once()
    assert email.sent == []

    clock.set(local(MONDAY, 18, 0))
    await worker.run_once()
    [agenda] = email.sent
    assert agenda.to == INBOX
    assert "agenda" in agenda.subject
    lines = agenda.body.splitlines()
    assert lines[1:] == [
        "09:30 Dr. Popescu, ORL consultation, APT-AAAAA2: not confirmed",
        "10:30 Dr. Popescu, ORL consultation, APT-AAAAA3: confirmed",
    ]

    clock.set(local(MONDAY, 23, 0))
    await worker.run_once()
    assert len(email.sent) == 1  # once per day

    clock.set(local(TUESDAY, 18, 5))
    await worker.run_once()
    assert len(email.sent) == 2
    assert email.sent[1].body.splitlines()[1:] == [
        "09:00 Dr. Popescu, ORL consultation, APT-AAAAA5: not confirmed"
    ]


async def test_T_P5_18_empty_day_says_so(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, clock: FakeClock, email: FakeEmail
) -> None:
    await set_inbox(desk, INBOX)
    clock.set(local(MONDAY, 18, 30))
    await worker.run_once()
    assert email.sent[0].body.splitlines()[1:] == ["No appointments."]


async def test_T_P5_18_no_inbox_or_suspended_sends_nothing(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, clock: FakeClock, email: FakeEmail
) -> None:
    clock.set(local(MONDAY, 18, 30))
    await set_inbox(desk, None)
    await worker.run_once()
    await set_inbox(desk, INBOX, "suspended")
    await worker.run_once()
    assert email.sent == []
