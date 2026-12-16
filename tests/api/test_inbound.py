"""T-P5-15: inbound provider callbacks (SPEC 10.2 Inbound). Twilio requests carry
`X-Twilio-Signature` (base64 HMAC-SHA1 with the auth token over the public URL followed by
every form parameter, sorted by name, as name+value); Brevo events carry the configured
webhook token as `Authorization: Bearer`."""

import base64
import hashlib
import hmac
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from appointments.worker.runner import Worker
from tests.api.booking import PHONE, TUESDAY, Desk, commit, desk, held, local
from tests.api.conftest import BREVO_TOKEN, PUBLIC_BASE_URL, TWILIO_TOKEN
from tests.fakes.clock import FakeClock
from tests.fakes.email import FakeEmail
from tests.fakes.messaging import FakeMessaging

__all__ = ["desk"]


def signed(path: str, form: dict[str, str], token: str = TWILIO_TOKEN) -> dict[str, str]:
    payload = PUBLIC_BASE_URL + path + "".join(k + form[k] for k in sorted(form))
    digest = hmac.new(token.encode(), payload.encode(), hashlib.sha1).digest()
    return {"X-Twilio-Signature": base64.b64encode(digest).decode()}


async def post_twilio(
    api: httpx.AsyncClient, path: str, form: dict[str, str], headers: dict[str, str] | None
) -> httpx.Response:
    return await api.post(path, data=form, headers=headers if headers is not None else {})


@pytest.fixture
async def reminded(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, clock: FakeClock
) -> dict[str, Any]:
    hold_id = await held(
        api, desk, local(TUESDAY, 9, 30), client={"phone": PHONE, "email": "a@b.eu"}
    )
    response = await commit(api, desk, hold_id, consents=["whatsapp", "sms", "email"])
    assert response.status_code == 201
    clock.set(local(TUESDAY, 7, 0))  # before the confirmation deadline
    await desk.conn.execute(text("UPDATE reminders SET send_at = :t"), {"t": clock.now()})
    await worker.run_once()
    body: dict[str, Any] = response.json()
    return body


MESSAGES = "/v1/inbound/twilio/messages"
STATUS = "/v1/inbound/twilio/status"
BREVO = "/v1/inbound/brevo/events"


async def test_T_P5_15_signed_twilio_reply_is_routed(
    api: httpx.AsyncClient, desk: Desk, reminded: dict[str, Any]
) -> None:
    form = {
        "From": f"whatsapp:{PHONE}",
        "To": "whatsapp:+40700000000",
        "Body": "",
        "ButtonPayload": f"confirm:{reminded['reference_code']}",
        "MessageSid": "SM1",
    }
    response = await post_twilio(api, MESSAGES, form, signed(MESSAGES, form))
    assert response.status_code == 204, response.text
    assert (await desk.row(reminded["id"])).status == "confirmed"


async def test_T_P5_15_sms_keyword_reply_is_routed(
    api: httpx.AsyncClient, desk: Desk, reminded: dict[str, Any]
) -> None:
    form = {"From": PHONE, "Body": "1", "MessageSid": "SM2"}
    response = await post_twilio(api, MESSAGES, form, signed(MESSAGES, form))
    assert response.status_code == 204
    assert (await desk.row(reminded["id"])).status == "confirmed"


@pytest.mark.parametrize(
    "headers",
    [
        None,  # missing
        {"X-Twilio-Signature": "bm90IGEgc2lnbmF0dXJl"},
        {"X-Twilio-Signature": "\u00e9".encode("latin-1")},  # non-ASCII
        "wrong-token",
        "tampered",
    ],
)
async def test_T_P5_15_invalid_twilio_signature_is_403(
    api: httpx.AsyncClient, desk: Desk, reminded: dict[str, Any], headers: Any
) -> None:
    form = {"From": PHONE, "Body": "1", "MessageSid": "SM3"}
    if headers == "wrong-token":
        headers = signed(MESSAGES, form, token="not-the-token")
    elif headers == "tampered":
        headers = signed(MESSAGES, {**form, "Body": "2"})
    for path in (MESSAGES, STATUS):
        response = await post_twilio(api, path, form, headers)
        assert response.status_code == 403, response.text
        assert response.json()["code"] == "unauthorized"
    assert (await desk.row(reminded["id"])).status == "booked"


async def test_T_P5_15_twilio_status_callback_updates_and_falls_back(
    api: httpx.AsyncClient,
    desk: Desk,
    reminded: dict[str, Any],
    worker: Worker,
    messaging: FakeMessaging,
) -> None:
    reminder_sid = messaging.sent[-1]
    assert reminder_sid.template == "reminder"
    sid = f"fake-whatsapp-{len(messaging.sent)}"
    delivered = {"MessageSid": "fake-whatsapp-1", "MessageStatus": "delivered"}
    assert (await post_twilio(api, STATUS, delivered, signed(STATUS, delivered))).status_code == 204
    failed = {"MessageSid": sid, "MessageStatus": "undelivered", "ErrorCode": "63016"}
    assert (await post_twilio(api, STATUS, failed, signed(STATUS, failed))).status_code == 204
    unknown = {"MessageSid": "SMunknown", "MessageStatus": "failed"}
    assert (await post_twilio(api, STATUS, unknown, signed(STATUS, unknown))).status_code == 204
    await worker.run_once()
    statuses = await desk.conn.execute(
        text("SELECT template_key, channel, status FROM notifications ORDER BY created_at, channel")
    )
    assert [tuple(r) for r in statuses] == [
        ("booking_confirmed", "whatsapp", "delivered"),
        ("reminder", "whatsapp", "failed"),
        ("reminder", "sms", "sent"),
    ]


async def test_T_P5_15_brevo_token_checked_and_events_applied(
    api: httpx.AsyncClient,
    desk: Desk,
    reminded: dict[str, Any],
    worker: Worker,
    messaging: FakeMessaging,
    email: FakeEmail,
) -> None:
    messaging.fail("whatsapp", "sms")
    await api.post(f"/v1/appointments/{reminded['id']}/cancel", headers=desk.tenant.headers())
    await desk.conn.execute(
        text("UPDATE clients SET preferred_channel = 'email'"),
    )
    hold_id = await held(api, desk, local(TUESDAY, 11), client={"phone": PHONE})
    await commit(api, desk, hold_id)
    await worker.run_once()
    assert email.sent  # the confirmation went by email
    message_id = "fake-email-1"
    event = {"event": "hard_bounce", "message-id": message_id, "email": "a@b.eu"}

    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": BREVO_TOKEN}):
        refused = await api.post(BREVO, json=event, headers=headers)
        assert refused.status_code == 403
        assert refused.json()["code"] == "unauthorized"
    accepted = await api.post(BREVO, json=event, headers={"Authorization": f"Bearer {BREVO_TOKEN}"})
    assert accepted.status_code == 204
    row = (
        await desk.conn.execute(
            text("SELECT status FROM notifications WHERE provider_message_id = :m"),
            {"m": message_id},
        )
    ).one()
    assert row.status == "failed"
    ignored = await api.post(
        BREVO,
        json={"event": "unsubscribed", "message-id": "nope"},
        headers={"Authorization": f"Bearer {BREVO_TOKEN}"},
    )
    assert ignored.status_code == 204


async def test_T_P5_15_brevo_token_with_non_ascii_characters_is_refused(
    api: httpx.AsyncClient,
) -> None:
    headers = {b"Authorization": "Bearer \u00e9".encode("latin-1")}
    refused = await api.post(BREVO, json={"event": "delivered"}, headers=headers)
    assert refused.status_code == 403
    assert refused.json()["code"] == "unauthorized"


async def test_T_P5_15_unconfigured_providers_refuse_callbacks(
    api_without_provider_secrets: httpx.AsyncClient,
) -> None:
    form = {"From": PHONE, "Body": "1"}
    response = await api_without_provider_secrets.post(
        MESSAGES, data=form, headers=signed(MESSAGES, form, token="")
    )
    assert response.status_code == 403
    brevo = await api_without_provider_secrets.post(
        BREVO, json={"event": "delivered"}, headers={"Authorization": "Bearer "}
    )
    assert brevo.status_code == 403
