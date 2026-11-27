"""Worker jobs: T-P5-13 confirmation deadline (BR-10), T-P5-14 hold expiry (BR-04).

The appointment is Tuesday 09:30 local; the default confirmation deadline is 120 minutes,
so the deadline is 07:30.
"""

from datetime import timedelta
from typing import Any

import httpx
from sqlalchemy import text

from appointments.worker.runner import Worker
from tests.api.booking import TUESDAY, Desk, commit, desk, held, local
from tests.fakes.clock import FakeClock
from tests.fakes.messaging import FakeMessaging
from tests.fakes.waitlist import RecordingWaitlist

__all__ = ["desk"]


async def book(api: httpx.AsyncClient, desk: Desk, hh: int = 9, mm: int = 30) -> dict[str, Any]:
    hold_id = await held(api, desk, local(TUESDAY, hh, mm))
    response = await commit(api, desk, hold_id, consents=["whatsapp"])
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def inbox(desk: Desk) -> list[tuple[str, Any]]:
    rows = await desk.conn.execute(
        text("SELECT kind, appointment_id FROM inbox_items WHERE company_id = :c"),
        {"c": desk.tenant.company_id},
    )
    return [(r.kind, str(r.appointment_id)) for r in rows]


async def test_T_P5_13_auto_cancel_at_the_deadline(
    api: httpx.AsyncClient,
    desk: Desk,
    worker: Worker,
    clock: FakeClock,
    waitlist: RecordingWaitlist,
    messaging: FakeMessaging,
) -> None:
    await desk.set_service(deadline_policy="auto_cancel")
    booked = await book(api, desk)
    confirmed = await book(api, desk, 10)
    await desk.conn.execute(
        text("UPDATE appointments SET status = 'confirmed' WHERE id = :a"), {"a": confirmed["id"]}
    )
    clock.set(local(TUESDAY, 7, 29))
    await worker.run_once()
    assert (await desk.row(booked["id"])).status == "booked"

    clock.set(local(TUESDAY, 7, 30))
    counts = await worker.run_once()

    assert counts["deadlines"] == 1
    row = await desk.row(booked["id"])
    assert (row.status, row.cancel_reason, row.cancelled_at) == (
        "cancelled",
        "auto_deadline",
        clock.now(),
    )
    assert (await desk.row(confirmed["id"])).status == "confirmed"
    assert [str(a["id"]) for a in waitlist.freed] == [booked["id"]]
    assert "auto_cancelled" in [m.template for m in messaging.sent]
    reminders = await desk.conn.scalars(
        text("SELECT status FROM reminders WHERE appointment_id = :a"), {"a": booked["id"]}
    )
    assert set(reminders) == {"cancelled"}
    actor = await desk.conn.scalar(
        text(
            "SELECT actor_type FROM appointment_events WHERE appointment_id = :a "
            "AND to_status = 'cancelled'"
        ),
        {"a": booked["id"]},
    )
    assert actor == "system"
    assert (await worker.run_once())["deadlines"] == 0


async def test_T_P5_13_keep_unconfirmed_creates_one_inbox_item(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, clock: FakeClock
) -> None:
    booked = await book(api, desk)
    clock.set(local(TUESDAY, 8))
    await worker.run_once()
    await worker.run_once()
    assert (await desk.row(booked["id"])).status == "booked"
    assert await inbox(desk) == [("unconfirmed", booked["id"])]


async def test_T_P5_13_service_deadline_override_and_started_appointments(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, clock: FakeClock
) -> None:
    await desk.set_service(confirmation_deadline_minutes=30)
    booked = await book(api, desk)
    clock.set(local(TUESDAY, 8, 59))
    await worker.run_once()
    assert await inbox(desk) == []
    clock.set(local(TUESDAY, 9, 30))  # already started: no deadline handling any more
    await worker.run_once()
    assert await inbox(desk) == []
    assert (await desk.row(booked["id"])).status == "booked"


async def test_T_P5_14_hold_expiry_job_releases_expired_holds(
    api: httpx.AsyncClient,
    desk: Desk,
    worker: Worker,
    clock: FakeClock,
    waitlist: RecordingWaitlist,
) -> None:
    expiring = await held(api, desk, local(TUESDAY, 9, 30))
    clock.advance(timedelta(minutes=3))
    live = await held(api, desk, local(TUESDAY, 10, 30))
    clock.advance(timedelta(minutes=2))  # the first hold is now exactly at its expiry

    counts = await worker.run_once()

    assert counts["holds"] == 1
    assert (await desk.row(expiring)).status == "expired"
    assert (await desk.row(live)).status == "held"
    assert [str(a["id"]) for a in waitlist.freed] == [expiring]
    availability = await api.get(
        "/v1/availability",
        params={
            "service_id": str(desk.service_id),
            "from": local(TUESDAY, 9, 30).isoformat(),
            "to": local(TUESDAY, 9, 31).isoformat(),
        },
        headers=desk.tenant.headers(),
    )
    assert [s["start"] for s in availability.json()["slots"]] == ["2026-03-03T09:30:00+02:00"]


async def test_T_P5_13_auto_cancel_with_several_companies(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, clock: FakeClock, tenant_b: Any
) -> None:
    """The worker (`app_jobs`) bypasses RLS: company settings come from the tenant context,
    not from "the one visible company"."""
    await desk.set_service(deadline_policy="auto_cancel")
    booked = await book(api, desk)
    clock.set(local(TUESDAY, 7, 30))

    counts = await worker.run_once()

    assert counts["deadlines"] == 1
    assert (await desk.row(booked["id"])).status == "cancelled"


async def test_T_P3_04_worker_availability_ignores_other_companies_closures(
    desk: Desk, tenant_b: Any, database: Any
) -> None:
    """As `app_jobs` (no RLS) a company-wide closure of another company must not apply."""
    from appointments.db.tenancy import apply_tenant_context
    from appointments.services.availability import find_slots, service_context
    from tests.fakes.clock import FakeClock as _Clock
    from tests.integration import factories

    await factories.create_schedule_exception(
        desk.conn, tenant_b.company_id, "closed", local(TUESDAY, 0), local(TUESDAY, 23)
    )
    async with database.jobs() as conn:
        await apply_tenant_context(conn, desk.tenant.company_id)
        ctx = await service_context(conn, desk.service_id)
        found = await find_slots(conn, ctx, limit=100, now=_Clock(local(TUESDAY, 0)).now())

    assert found.slots[0].start == local(TUESDAY, 9)
