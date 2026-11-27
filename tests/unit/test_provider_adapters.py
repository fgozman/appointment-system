"""Twilio and Brevo adapters behind `MessagingPort` and `EmailPort` (Phase 5), tested with
respx: no network. Failures raise `DeliveryError` without message content."""

import json
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

import httpx
import pytest
import respx

from appointments.adapters.brevo import BREVO_SEND_URL, BrevoEmail
from appointments.adapters.twilio import CONTENT_URL, TwilioMessaging
from appointments.ports.messaging import DeliveryError
from tests.fakes.clock import FakeClock

SID = "AC0123"
MESSAGES = f"https://api.twilio.com/2010-04-01/Accounts/{SID}/Messages.json"
STATUS_URL = "https://api.example.eu/v1/inbound/twilio/status"


def form(request: httpx.Request) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}


@pytest.fixture
async def twilio() -> TwilioMessaging:
    return TwilioMessaging(
        httpx.AsyncClient(),
        account_sid=SID,
        auth_token="tok",
        whatsapp_from="+40700000001",
        sms_from="+40700000002",
        status_callback_url=STATUS_URL,
        clock=FakeClock(datetime(2026, 3, 2, 9, tzinfo=UTC)),
    )


@respx.mock
async def test_P5_twilio_sms(twilio: TwilioMessaging) -> None:
    route = respx.post(MESSAGES).mock(return_value=httpx.Response(201, json={"sid": "SM1"}))
    assert await twilio.send_sms("+40721234567", "Salut") == "SM1"
    request = route.calls.last.request
    assert form(request) == {
        "To": "+40721234567",
        "From": "+40700000002",
        "Body": "Salut",
        "StatusCallback": STATUS_URL,
    }
    assert request.headers["Authorization"].startswith("Basic ")


@respx.mock
async def test_P5_twilio_whatsapp_template_by_name_with_numbered_variables(
    twilio: TwilioMessaging,
) -> None:
    content = respx.get(CONTENT_URL).mock(
        return_value=httpx.Response(
            200,
            json={"contents": [{"friendly_name": "reminder", "sid": "HX123"}], "meta": {}},
        )
    )
    route = respx.post(MESSAGES).mock(return_value=httpx.Response(201, json={"sid": "SM2"}))
    variables = {"service": "ORL", "start_local": "2026-03-03 09:30"}
    assert await twilio.send_whatsapp("+40721234567", "reminder", variables) == "SM2"
    sent = form(route.calls.last.request)
    assert sent["To"] == "whatsapp:+40721234567"
    assert sent["From"] == "whatsapp:+40700000001"
    assert sent["ContentSid"] == "HX123"
    assert json.loads(sent["ContentVariables"]) == {"1": "ORL", "2": "2026-03-03 09:30"}
    await twilio.send_whatsapp("+40721234567", "reminder", variables)
    assert content.call_count == 1  # the template list is cached
    with pytest.raises(DeliveryError):
        await twilio.send_whatsapp("+40721234567", "not_approved", variables)


@respx.mock
async def test_P5_twilio_template_cache_expires(twilio: TwilioMessaging) -> None:
    content = respx.get(CONTENT_URL).mock(
        return_value=httpx.Response(200, json={"contents": [], "meta": {}})
    )
    for _ in range(2):
        with pytest.raises(DeliveryError):
            await twilio.send_whatsapp("+40721234567", "reminder", {})
    assert content.call_count == 1
    twilio._clock.advance(timedelta(minutes=11))  # type: ignore[attr-defined]
    with pytest.raises(DeliveryError):
        await twilio.send_whatsapp("+40721234567", "reminder", {})
    assert content.call_count == 2


@respx.mock
@pytest.mark.parametrize(
    "response",
    [httpx.Response(400, json={"message": "+40721234567 is not a valid number"}), None],
)
async def test_P5_twilio_failures_raise_without_content(
    twilio: TwilioMessaging, response: httpx.Response | None
) -> None:
    route = respx.post(MESSAGES)
    if response is None:
        route.mock(side_effect=httpx.ConnectError("down"))
    else:
        route.mock(return_value=response)
    with pytest.raises(DeliveryError) as raised:
        await twilio.send_sms("+40721234567", "secret text")
    assert "secret text" not in str(raised.value)
    assert "+40721234567" not in str(raised.value)


@respx.mock
async def test_P5_brevo_email() -> None:
    route = respx.post(BREVO_SEND_URL).mock(
        return_value=httpx.Response(201, json={"messageId": "<abc@smtp-relay>"})
    )
    brevo = BrevoEmail(httpx.AsyncClient(), api_key="key", sender="noreply@example.eu")
    assert await brevo.send("ana@example.eu", "Subiect", "Text") == "<abc@smtp-relay>"
    request = route.calls.last.request
    assert request.headers["api-key"] == "key"
    assert json.loads(request.content) == {
        "sender": {"email": "noreply@example.eu"},
        "to": [{"email": "ana@example.eu"}],
        "subject": "Subiect",
        "textContent": "Text",
    }
    route.mock(return_value=httpx.Response(401, json={"message": "unauthorized"}))
    with pytest.raises(DeliveryError):
        await brevo.send("ana@example.eu", "s", "b")
    route.mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(DeliveryError):
        await brevo.send("ana@example.eu", "s", "b")


@respx.mock
async def test_T_P8_12_twilio_whatsapp_free_text_reply(twilio: TwilioMessaging) -> None:
    route = respx.post(MESSAGES).mock(return_value=httpx.Response(201, json={"sid": "SM9"}))
    assert await twilio.send_whatsapp_text("+40721234567", "Free times:\n1. 09:00") == "SM9"
    sent = form(route.calls.last.request)
    assert sent["To"] == "whatsapp:+40721234567"
    assert sent["From"] == "whatsapp:+40700000001"
    assert sent["Body"] == "Free times:\n1. 09:00"
    assert "ContentSid" not in sent


async def test_T_P8_12_unconfigured_messaging_refuses_free_text() -> None:
    from appointments.adapters.unconfigured import UnconfiguredMessaging

    with pytest.raises(DeliveryError):
        await UnconfiguredMessaging().send_whatsapp_text("+40721234567", "x")
