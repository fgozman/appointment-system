"""T-P5-17: every new inbox item alerts staff (SPEC 9 `staff_alert`): an email to the
company's `inbox_email`, a WhatsApp to `staff_whatsapp_e164` with SMS as its fallback, and
the `inbox_item.created` webhook. Staff alerts need no client consent."""

from typing import Any

import httpx
import respx
from sqlalchemy import text

from appointments.worker.runner import Worker
from tests.api.booking import PHONE, TUESDAY, Desk, commit, desk, held, local
from tests.fakes.clock import FakeClock
from tests.fakes.email import FakeEmail
from tests.fakes.messaging import FakeMessaging

__all__ = ["desk"]
STAFF_PHONE = "+40731111111"
INBOX = "programari@clinica.example.eu"


async def configure(desk: Desk, inbox_email: str | None, staff_phone: str | None) -> None:
    await desk.conn.execute(
        text("UPDATE companies SET inbox_email = :e, staff_whatsapp_e164 = :p WHERE id = :c"),
        {"e": inbox_email, "p": staff_phone, "c": desk.tenant.company_id},
    )


async def unconfirmed(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, clock: FakeClock
) -> dict[str, Any]:
    """A booking without consent (no client messages) that misses its 07:30 deadline."""
    hold_id = await held(api, desk, local(TUESDAY, 9, 30))
    booked: dict[str, Any] = (await commit(api, desk, hold_id)).json()
    clock.set(local(TUESDAY, 7, 30))
    await worker.run_once()
    return booked


async def test_T_P5_17_alert_reaches_inbox_email_and_staff_whatsapp(
    api: httpx.AsyncClient,
    desk: Desk,
    worker: Worker,
    clock: FakeClock,
    messaging: FakeMessaging,
    email: FakeEmail,
) -> None:
    await configure(desk, INBOX, STAFF_PHONE)
    booked = await unconfirmed(api, desk, worker, clock)

    [mail] = email.sent
    assert mail.to == INBOX
    assert "unconfirmed" in mail.subject
    assert booked["reference_code"] in mail.body
    assert PHONE in mail.body
    [whatsapp] = messaging.sent
    assert (whatsapp.channel, whatsapp.to, whatsapp.template) == (
        "whatsapp",
        STAFF_PHONE,
        "staff_alert",
    )
    rows = await desk.conn.execute(
        text("SELECT client_id, channel FROM notifications WHERE template_key = 'staff_alert'")
    )
    assert sorted((r.client_id, r.channel) for r in rows) == [
        (None, "email"),
        (None, "whatsapp"),
    ]


async def test_T_P5_17_sms_when_staff_whatsapp_fails(
    api: httpx.AsyncClient,
    desk: Desk,
    worker: Worker,
    clock: FakeClock,
    messaging: FakeMessaging,
    email: FakeEmail,
) -> None:
    await configure(desk, None, STAFF_PHONE)
    messaging.fail("whatsapp")
    await unconfirmed(api, desk, worker, clock)
    assert email.sent == []
    assert [(m.channel, m.to) for m in messaging.sent] == [("sms", STAFF_PHONE)]
    assert "unconfirmed" in messaging.sent[0].text


async def test_T_P5_17_no_staff_contacts_still_keeps_the_inbox_item(
    api: httpx.AsyncClient,
    desk: Desk,
    worker: Worker,
    clock: FakeClock,
    messaging: FakeMessaging,
    email: FakeEmail,
) -> None:
    await configure(desk, None, None)
    await unconfirmed(api, desk, worker, clock)
    assert messaging.sent == []
    assert email.sent == []
    kinds = await desk.conn.scalars(text("SELECT kind FROM inbox_items"))
    assert list(kinds) == ["unconfirmed"]


async def test_T_P5_17_inbox_item_created_webhook(
    api: httpx.AsyncClient,
    desk: Desk,
    worker: Worker,
    clock: FakeClock,
    http_mock: respx.MockRouter,
) -> None:
    hook = "https://hooks.example.eu/inbox"
    created = await api.post(
        "/v1/webhook-endpoints",
        json={"url": hook, "event_types": ["inbox_item.created"]},
        headers=desk.tenant.headers(),
    )
    assert created.status_code == 201
    route = http_mock.post(hook).mock(return_value=httpx.Response(200))
    booked = await unconfirmed(api, desk, worker, clock)
    data = route.calls.last.request.read()
    assert b'"type":"inbox_item.created"' in data
    assert booked["id"].encode() in data
    assert b'"kind":"unconfirmed"' in data
