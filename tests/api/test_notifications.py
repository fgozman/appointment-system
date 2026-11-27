"""Notifications (SPEC 9, BR-12): T-P5-02 channel choice with consent, T-P5-03 send-failure
fallback, T-P5-04 status callbacks. Bookings come through the API; the worker sends the
queued rows as `app_jobs` on the same rolled-back connection."""

import logging
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from appointments.services import notifications
from appointments.worker.runner import Worker
from tests.api.booking import PHONE, TUESDAY, Desk, commit, desk, held, local
from tests.api.database import SharedConnectionDatabase
from tests.fakes.clock import FakeClock
from tests.fakes.email import FakeEmail
from tests.fakes.messaging import FakeMessaging

__all__ = ["desk"]
EMAIL = "ana@example.eu"


async def book(api: httpx.AsyncClient, desk: Desk, **values: Any) -> dict[str, Any]:
    hold_id = await held(
        api, desk, local(TUESDAY, 9, 30), client={"phone": PHONE, "email": EMAIL, "name": "Ana"}
    )
    response = await commit(api, desk, hold_id, **values)
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def rows(desk: Desk, key: str = "booking_confirmed") -> list[Any]:
    result = await desk.conn.execute(
        text(
            "SELECT * FROM notifications WHERE template_key = :k AND company_id = :c "
            "ORDER BY created_at, channel"
        ),
        {"k": key, "c": desk.tenant.company_id},
    )
    return list(result)


async def test_T_P5_02_confirmation_goes_to_the_preferred_channel_with_consent(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, messaging: FakeMessaging
) -> None:
    booked = await book(api, desk, preferred_channel="sms", consents=["sms", "whatsapp"])
    assert messaging.sent == []  # queued in the booking transaction, sent by the worker

    await worker.run_once()

    assert [(m.channel, m.to) for m in messaging.sent] == [("sms", PHONE)]
    sms = messaging.sent[0].text
    assert booked["reference_code"] in sms
    assert "2026-03-03 09:30 (Europe/Bucharest)" in sms
    [row] = await rows(desk)
    assert (row.channel, row.status, row.recipient) == ("sms", "sent", PHONE)
    assert str(row.appointment_id) == booked["id"]
    assert row.provider_message_id == "fake-sms-1"


async def test_T_P5_02_without_consent_the_next_channel_is_used(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, messaging: FakeMessaging, email: FakeEmail
) -> None:
    await book(api, desk, preferred_channel="whatsapp", consents=["email"])
    await worker.run_once()
    assert messaging.sent == []
    assert [e.to for e in email.sent] == [EMAIL]
    assert "booking" in email.sent[0].subject


async def test_T_P5_02_no_preference_follows_the_company_fallback_order(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, messaging: FakeMessaging
) -> None:
    await book(api, desk, consents=["sms", "whatsapp", "email"])
    await worker.run_once()
    assert [m.channel for m in messaging.sent] == ["whatsapp"]
    assert messaging.sent[0].template == "booking_confirmed"


async def test_T_P5_02_no_consent_at_all_sends_nothing_and_logs(
    api: httpx.AsyncClient,
    desk: Desk,
    worker: Worker,
    messaging: FakeMessaging,
    email: FakeEmail,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="appointments")
    await book(api, desk, preferred_channel="sms")
    await worker.run_once()
    assert messaging.sent == []
    assert email.sent == []
    assert await rows(desk) == []
    assert any("no channel with consent" in r.getMessage() for r in caplog.records)
    assert all(PHONE not in r.getMessage() and EMAIL not in r.getMessage() for r in caplog.records)


async def test_T_P5_02_withdrawn_consent_counts_latest_record(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, messaging: FakeMessaging, email: FakeEmail
) -> None:
    hold_id = await held(api, desk, local(TUESDAY, 9, 30), client={"phone": PHONE, "email": EMAIL})
    client_id = await desk.conn.scalar(
        text("SELECT id FROM clients WHERE phone_e164 = :p"), {"p": PHONE}
    )
    for granted, minutes in ((True, 1), (False, 2)):
        await desk.conn.execute(
            text(
                "INSERT INTO client_consents (company_id, client_id, channel, granted, source, "
                "recorded_at) VALUES (:co, :cl, 'whatsapp', :g, 'test', "
                "now() + make_interval(mins => :m))"
            ),
            {"co": desk.tenant.company_id, "cl": client_id, "g": granted, "m": minutes},
        )
    response = await commit(api, desk, hold_id, consents=["email"])
    assert response.status_code == 201
    await worker.run_once()
    assert messaging.sent == []
    assert len(email.sent) == 1


async def test_T_P5_02_consents_are_recorded_append_only(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock
) -> None:
    await book(api, desk, consents=["sms", "email"])
    result = await desk.conn.execute(
        text("SELECT channel, granted, source, recorded_at FROM client_consents ORDER BY channel")
    )
    assert [tuple(r) for r in result] == [
        ("sms", True, "api", clock.now()),
        ("email", True, "api", clock.now()),
    ]


async def test_T_P5_03_send_failure_falls_back_whatsapp_sms_email(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, messaging: FakeMessaging, email: FakeEmail
) -> None:
    await book(api, desk, preferred_channel="whatsapp", consents=["whatsapp", "sms", "email"])
    messaging.fail("whatsapp", "sms")

    await worker.run_once()

    assert messaging.sent == []
    assert len(email.sent) == 1
    statuses = [(r.channel, r.status) for r in await rows(desk)]
    assert statuses == [("whatsapp", "failed"), ("sms", "failed"), ("email", "sent")]
    assert all(r.error in (None, "send failed") for r in await rows(desk))


async def test_T_P5_03_every_channel_failing_ends_failed(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, messaging: FakeMessaging, email: FakeEmail
) -> None:
    await book(api, desk, consents=["sms", "email"])
    messaging.fail("sms")
    email.failing = True
    await worker.run_once()
    assert [(r.channel, r.status) for r in await rows(desk)] == [
        ("sms", "failed"),
        ("email", "failed"),
    ]


async def status_update(
    database: SharedConnectionDatabase, desk: Desk, provider_id: str, status: str, clock: FakeClock
) -> None:
    async with database.tenant(desk.tenant.company_id) as conn:
        await notifications.apply_status(conn, provider_id, status, clock.now())


async def test_T_P5_04_status_failed_triggers_fallback(
    api: httpx.AsyncClient,
    desk: Desk,
    worker: Worker,
    messaging: FakeMessaging,
    database: SharedConnectionDatabase,
    clock: FakeClock,
) -> None:
    await book(api, desk, consents=["whatsapp", "sms"])
    await worker.run_once()
    assert [m.channel for m in messaging.sent] == ["whatsapp"]

    await status_update(database, desk, "fake-whatsapp-1", "failed", clock)
    await worker.run_once()

    assert [m.channel for m in messaging.sent] == ["whatsapp", "sms"]
    assert [(r.channel, r.status) for r in await rows(desk)] == [
        ("whatsapp", "failed"),
        ("sms", "sent"),
    ]
    # a repeated `failed` callback does not fall back twice
    await status_update(database, desk, "fake-whatsapp-1", "failed", clock)
    await worker.run_once()
    assert len(messaging.sent) == 2


@pytest.mark.parametrize("status", ["delivered", "read"])
async def test_T_P5_04_status_delivered_updates_the_row(
    api: httpx.AsyncClient,
    desk: Desk,
    worker: Worker,
    database: SharedConnectionDatabase,
    clock: FakeClock,
    status: str,
) -> None:
    await book(api, desk, consents=["whatsapp"])
    await worker.run_once()
    await status_update(database, desk, "fake-whatsapp-1", status, clock)
    [row] = await rows(desk)
    assert row.status == "delivered"
    # unknown ids are ignored
    await status_update(database, desk, "no-such-id", "failed", clock)


async def test_T_P5_02_suspended_company_sends_nothing(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, messaging: FakeMessaging
) -> None:
    await book(api, desk, consents=["whatsapp"])
    await desk.conn.execute(
        text("UPDATE companies SET status = 'suspended', suspended_at = now() WHERE id = :c"),
        {"c": desk.tenant.company_id},
    )
    await worker.run_once()
    assert messaging.sent == []
    [row] = await rows(desk)
    assert row.status == "skipped"
