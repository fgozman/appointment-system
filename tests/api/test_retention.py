"""T-P9-03: the nightly retention job applies every row of SPEC 14 with the company's
`retention_policy` (fixed clock). It runs once per company per local day, from 03:00
company time, as the worker (`app_jobs`).

Defaults: transcripts 90 days after the session ended; appointments anonymised 24 months
after they ended; waitlist entries 30 days after their end; notifications 90 days; audit
log and security events 24 months; clients with no active appointment 24 months after
their last activity (erased, consents with them).
"""

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import text

from appointments.worker.runner import Worker
from tests.api.booking import Desk, desk
from tests.fakes.clock import FakeClock
from tests.integration import factories

__all__ = ["desk"]

TZ = ZoneInfo("Europe/Bucharest")
# 03:00 company time, in UTC: day periods are real time (wall-clock arithmetic on a
# Bucharest datetime would be an hour off across the March DST change).
RUN = datetime(2028, 6, 1, 3, 0, tzinfo=TZ).astimezone(UTC)
DAY = timedelta(days=1)


def months_before(moment: datetime, months: int) -> datetime:
    """Calendar months back at the same company wall time."""
    local = moment.astimezone(TZ)
    year, month = divmod(local.month - 1 - months, 12)
    return local.replace(year=local.year + year, month=month + 1)


async def _scalar(desk: Desk, sql: str, **params: Any) -> Any:
    return await desk.conn.scalar(text(sql), params)


async def _run(worker: Worker, clock: FakeClock, at: datetime = RUN) -> int:
    clock.set(at.astimezone(UTC))
    return (await worker.run_once())["retention"]


@pytest.fixture
async def client_id(desk: Desk) -> uuid.UUID:
    """A client still active (recent activity) so only the rule under test applies."""
    return await factories.create_client(
        desk.conn, desk.tenant.company_id, last_activity_at=RUN - DAY, name="Kept"
    )


async def _session(desk: Desk, client_id: uuid.UUID, ended_at: datetime | None) -> uuid.UUID:
    thread = f"thread-{uuid.uuid4()}"
    session_id = await desk.conn.scalar(
        text(
            "INSERT INTO sessions (company_id, client_id, channel, status, graph_thread_id, "
            "started_at, last_activity_at, ended_at) VALUES (:c, :client, 'chat', "
            "CAST(:status AS session_status), :t, :start, :start, :ended) RETURNING id"
        ),
        {
            "c": desk.tenant.company_id,
            "client": client_id,
            "status": "open" if ended_at is None else "closed",
            "t": thread,
            "start": (ended_at or RUN) - timedelta(minutes=10),
            "ended": ended_at,
        },
    )
    await desk.conn.execute(
        text(
            "INSERT INTO messages (company_id, session_id, role, content, created_at) "
            "VALUES (:c, :s, 'client', 'my text', :at)"
        ),
        {"c": desk.tenant.company_id, "s": session_id, "at": ended_at or RUN},
    )
    await desk.conn.execute(
        text(
            "INSERT INTO langgraph.checkpoints (thread_id, checkpoint_id, checkpoint) "
            "VALUES (:t, '1', '{}')"
        ),
        {"t": thread},
    )
    return uuid.UUID(str(session_id))


async def _messages(desk: Desk, session_id: uuid.UUID) -> int:
    return int(
        await _scalar(desk, "SELECT count(*) FROM messages WHERE session_id = :s", s=session_id)
    )


async def _checkpoints(desk: Desk, session_id: uuid.UUID) -> int:
    return int(
        await _scalar(
            desk,
            "SELECT count(*) FROM langgraph.checkpoints k JOIN sessions s "
            "ON s.graph_thread_id = k.thread_id WHERE s.id = :s",
            s=session_id,
        )
    )


# --- Schedule --------------------------------------------------------------------------------


async def test_T_P9_03_runs_once_per_company_per_local_night_from_3am(
    desk: Desk, worker: Worker, clock: FakeClock, client_id: uuid.UUID
) -> None:
    assert await _run(worker, clock, RUN - timedelta(minutes=1)) == 0
    assert await _run(worker, clock) == 1
    run_on = "SELECT retention_run_on FROM companies WHERE id = :c"
    assert await _scalar(desk, run_on, c=desk.tenant.company_id) == RUN.astimezone(TZ).date()
    late = await _session(desk, client_id, ended_at=RUN - 100 * DAY)
    assert await _run(worker, clock, RUN + timedelta(hours=20)) == 0  # same local day
    assert await _messages(desk, late) == 1
    assert await _run(worker, clock, RUN + DAY) == 1  # next night
    assert await _messages(desk, late) == 0


# --- One test per row of SPEC 14 ---------------------------------------------------------------


async def test_T_P9_03_transcripts_deleted_90_days_after_session_end(
    desk: Desk, worker: Worker, clock: FakeClock, client_id: uuid.UUID
) -> None:
    old = await _session(desk, client_id, ended_at=RUN - 90 * DAY - timedelta(minutes=1))
    recent = await _session(desk, client_id, ended_at=RUN - 89 * DAY)
    still_open = await _session(desk, client_id, ended_at=None)
    await desk.conn.execute(
        text("UPDATE sessions SET started_at = :s WHERE id = :id"),
        {"s": RUN - 400 * DAY, "id": still_open},
    )

    await _run(worker, clock)

    assert (await _messages(desk, old), await _checkpoints(desk, old)) == (0, 0)
    assert await _scalar(desk, "SELECT count(*) FROM sessions WHERE id = :s", s=old) == 1
    assert (await _messages(desk, recent), await _checkpoints(desk, recent)) == (1, 1)
    assert await _messages(desk, still_open) == 1


async def test_T_P9_03_appointments_anonymised_24_months_after_they_ended(
    desk: Desk, worker: Worker, clock: FakeClock, client_id: uuid.UUID
) -> None:
    cutoff = months_before(RUN, 24)
    data: dict[str, Any] = {"booking_data": {"patient": "Ana Pop"}, "payment_reference": "INV-1"}
    old = await desk.booked(cutoff - timedelta(minutes=31), client_id, status="completed", **data)
    recent = await desk.booked(cutoff + DAY, client_id, status="completed", **data)

    await _run(worker, clock)

    old_row, recent_row = await desk.row(old), await desk.row(recent)
    assert old_row.client_id is None
    assert old_row.booking_data == {}
    assert old_row.payment_reference is None
    assert old_row.anonymised_at == RUN
    assert old_row.status == "completed"
    assert (recent_row.client_id, recent_row.anonymised_at) == (client_id, None)
    assert recent_row.booking_data == {"patient": "Ana Pop"}


async def test_T_P9_03_waitlist_entries_deleted_30_days_after_their_end(
    desk: Desk, worker: Worker, clock: FakeClock, client_id: uuid.UUID
) -> None:
    async def entry(end: datetime) -> uuid.UUID:
        entry_id = await desk.conn.scalar(
            text(
                "INSERT INTO waitlist_entries (company_id, client_id, service_id, wanted, "
                "status, expires_at) VALUES (:c, :client, :s, tstzrange(:a, :b), "
                "'expired', :b) RETURNING id"
            ),
            {
                "c": desk.tenant.company_id,
                "client": client_id,
                "s": desk.service_id,
                "a": end - 5 * DAY,
                "b": end,
            },
        )
        await desk.conn.execute(
            text(
                "INSERT INTO waitlist_offers (company_id, entry_id, resource_id, period, "
                "status, offered_at, expires_at) VALUES (:c, :e, :r, tstzrange(:a, :b), "
                "'declined', :a, :a)"
            ),
            {
                "c": desk.tenant.company_id,
                "e": entry_id,
                "r": desk.resource_id,
                "a": end - DAY,
                "b": end - DAY + timedelta(minutes=30),
            },
        )
        return uuid.UUID(str(entry_id))

    old = await entry(RUN - 30 * DAY - timedelta(minutes=1))
    recent = await entry(RUN - 29 * DAY)

    await _run(worker, clock)

    count = "SELECT count(*) FROM waitlist_entries WHERE id = :e"
    offers = "SELECT count(*) FROM waitlist_offers WHERE entry_id = :e"
    assert (await _scalar(desk, count, e=old), await _scalar(desk, offers, e=old)) == (0, 0)
    assert (await _scalar(desk, count, e=recent), await _scalar(desk, offers, e=recent)) == (1, 1)


async def test_T_P9_03_notifications_deleted_after_90_days(
    desk: Desk, worker: Worker, clock: FakeClock, client_id: uuid.UUID
) -> None:
    async def notification(created_at: datetime) -> uuid.UUID:
        return uuid.UUID(
            str(
                await desk.conn.scalar(
                    text(
                        "INSERT INTO notifications (company_id, client_id, template_key, "
                        "channel, recipient, status, created_at) VALUES (:c, :client, "
                        "'reminder', 'sms', '+40700000001', 'delivered', :at) RETURNING id"
                    ),
                    {"c": desk.tenant.company_id, "client": client_id, "at": created_at},
                )
            )
        )

    old = await notification(RUN - 90 * DAY - timedelta(minutes=1))
    recent = await notification(RUN - 89 * DAY)

    await _run(worker, clock)

    count = "SELECT count(*) FROM notifications WHERE id = :n"
    assert (await _scalar(desk, count, n=old), await _scalar(desk, count, n=recent)) == (0, 1)


async def test_T_P9_03_audit_log_deleted_after_24_months(
    desk: Desk, worker: Worker, clock: FakeClock, client_id: uuid.UUID
) -> None:
    appointment = await desk.booked(RUN + DAY, client_id)  # future: never anonymised
    await desk.conn.execute(
        text(
            "INSERT INTO appointment_events (company_id, appointment_id, to_status, "
            "actor_type, created_at) VALUES (:c, :a, 'booked', 'system', :old), "
            "(:c, :a, 'booked', 'system', :recent)"
        ),
        {
            "c": desk.tenant.company_id,
            "a": appointment,
            "old": months_before(RUN, 24) - timedelta(minutes=1),
            "recent": months_before(RUN, 24) + DAY,
        },
    )
    before = await _scalar(
        desk, "SELECT count(*) FROM appointment_events WHERE appointment_id = :a", a=appointment
    )

    await _run(worker, clock)

    after = await _scalar(
        desk, "SELECT count(*) FROM appointment_events WHERE appointment_id = :a", a=appointment
    )
    assert after == before - 1


async def test_T_P9_03_security_events_deleted_after_24_months(
    desk: Desk, worker: Worker, clock: FakeClock, client_id: uuid.UUID
) -> None:
    async def event(company: uuid.UUID | None, created_at: datetime) -> uuid.UUID:
        return uuid.UUID(
            str(
                await desk.conn.scalar(
                    text(
                        "INSERT INTO security_events (company_id, actor_type, event_type, "
                        "outcome, created_at) VALUES (:c, 'system', 'test', 'success', :at) "
                        "RETURNING id"
                    ),
                    {"c": company, "at": created_at},
                )
            )
        )

    cutoff = months_before(RUN, 24)
    company = desk.tenant.company_id
    old, recent = await event(company, cutoff - DAY), await event(company, cutoff + DAY)
    platform_old = await event(None, cutoff - DAY)

    await _run(worker, clock)

    count = "SELECT count(*) FROM security_events WHERE id = :e"
    assert await _scalar(desk, count, e=old) == 0
    assert await _scalar(desk, count, e=recent) == 1
    assert await _scalar(desk, count, e=platform_old) == 0  # no company: default period


async def test_T_P9_03_inactive_clients_erased_with_their_consents(
    desk: Desk, worker: Worker, clock: FakeClock
) -> None:
    company = desk.tenant.company_id
    inactive_at = months_before(RUN, 24) - DAY

    async def client(last_activity: datetime | None, created: datetime) -> uuid.UUID:
        client_id = await factories.create_client(
            desk.conn, company, last_activity_at=last_activity, created_at=created
        )
        await desk.conn.execute(
            text(
                "INSERT INTO client_consents (company_id, client_id, channel, granted, "
                "source, recorded_at) VALUES (:c, :client, 'sms', true, 'api', :at)"
            ),
            {"c": company, "client": client_id, "at": created},
        )
        return client_id

    inactive = await client(inactive_at, inactive_at)
    past = await desk.booked(inactive_at - 30 * DAY, inactive, status="completed")
    never_active = await client(None, inactive_at)
    with_future = await client(inactive_at, inactive_at)
    await desk.booked(RUN + 3 * DAY, with_future)
    recent = await client(months_before(RUN, 24) + DAY, inactive_at)

    await _run(worker, clock)

    exists = "SELECT count(*) FROM clients WHERE id = :c"
    consents = "SELECT count(*) FROM client_consents WHERE client_id = :c"
    for gone in (inactive, never_active):
        assert await _scalar(desk, exists, c=gone) == 0
        assert await _scalar(desk, consents, c=gone) == 0
    for kept in (with_future, recent):
        assert await _scalar(desk, exists, c=kept) == 1
        assert await _scalar(desk, consents, c=kept) == 1
    row = await desk.row(past)
    assert (row.client_id, row.anonymised_at) == (None, RUN)
    erasure = "SELECT actor_type FROM client_erasures WHERE client_id = :c"
    assert await _scalar(desk, erasure, c=inactive) == "system"


async def test_T_P9_03_no_show_count_is_rolling_12_months(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, clock: FakeClock, client_id: uuid.UUID
) -> None:
    """SPEC 14 row "No-show count": computed (BR-15), so it drops out by itself; the job
    keeps the appointment until its own retention."""
    marked = months_before(RUN, 12) - DAY
    await desk.booked(marked, client_id, status="no_show", outcome_marked_at=marked)

    await _run(worker, clock)

    response = await api.get(f"/v1/clients/{client_id}", headers=desk.tenant.headers(("staff",)))
    assert response.json()["no_show_count"] == 0
    assert (
        await _scalar(desk, "SELECT count(*) FROM appointments WHERE client_id = :c", c=client_id)
        == 1
    )


async def test_T_P9_03_company_retention_policy_overrides_defaults(
    desk: Desk, worker: Worker, clock: FakeClock, client_id: uuid.UUID
) -> None:
    policy = {
        "messages_days": 7,
        "appointments_months": 24,
        "waitlist_days": 30,
        "notifications_days": 90,
        "audit_months": 24,
        "security_events_months": 24,
        "inactive_clients_months": 24,
    }
    await desk.conn.execute(
        text("UPDATE companies SET retention_policy = CAST(:p AS jsonb) WHERE id = :c"),
        {"p": json.dumps(policy), "c": desk.tenant.company_id},
    )
    old = await _session(desk, client_id, ended_at=RUN - 8 * DAY)
    recent = await _session(desk, client_id, ended_at=RUN - 6 * DAY)

    await _run(worker, clock)

    assert (await _messages(desk, old), await _messages(desk, recent)) == (0, 1)


async def test_T_P9_03_other_companies_data_is_left_alone(
    desk: Desk, worker: Worker, clock: FakeClock, client_id: uuid.UUID, tenant_b: Any
) -> None:
    """Each company's run touches its own rows only (`app_jobs` bypasses RLS)."""
    await desk.conn.execute(
        text("UPDATE companies SET retention_run_on = :d WHERE id = :c"),
        {
            "d": RUN.astimezone(TZ).date(),
            "c": desk.tenant.company_id,
        },  # company A already ran today
    )
    old = await _session(desk, client_id, ended_at=RUN - 100 * DAY)

    assert await _run(worker, clock) == 1  # only company B runs
    assert await _messages(desk, old) == 1


async def test_T_P9_03_erasing_an_inactive_client_keeps_another_companys_messages(
    desk: Desk, worker: Worker, clock: FakeClock, tenant_b: Any
) -> None:
    """The same phone is a client of both companies; only company A's client is inactive."""
    phone = "+40744000222"
    inactive_at = months_before(RUN, 24) - DAY
    await factories.create_client(
        desk.conn,
        desk.tenant.company_id,
        phone_e164=phone,
        last_activity_at=inactive_at,
        created_at=inactive_at,
    )
    other = await factories.create_client(
        desk.conn, tenant_b.company_id, phone_e164=phone, last_activity_at=RUN - DAY
    )
    kept = await desk.conn.scalar(
        text(
            "INSERT INTO notifications (company_id, client_id, template_key, channel, "
            "recipient, status, created_at) VALUES (:c, :client, 'reminder', 'sms', :p, "
            "'delivered', :at) RETURNING id"
        ),
        {"c": tenant_b.company_id, "client": other, "p": phone, "at": RUN - DAY},
    )

    await _run(worker, clock)

    assert await _scalar(desk, "SELECT count(*) FROM notifications WHERE id = :n", n=kept) == 1
    assert await _scalar(desk, "SELECT count(*) FROM clients WHERE phone_e164 = :p", p=phone) == 1


async def test_T_P9_03_suspended_companies_data_ages_out_too(
    desk: Desk, worker: Worker, clock: FakeClock, client_id: uuid.UUID
) -> None:
    await desk.conn.execute(
        text("UPDATE companies SET status = 'suspended', suspended_at = :at WHERE id = :c"),
        {"at": RUN - DAY, "c": desk.tenant.company_id},
    )
    old = await _session(desk, client_id, ended_at=RUN - 100 * DAY)

    await _run(worker, clock)

    assert await _messages(desk, old) == 0
