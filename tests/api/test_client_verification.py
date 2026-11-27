"""Client verification by one-time code (SPEC 10.2 `POST /v1/client-verifications`; BR-07;
Phase 4 T-P4-10)."""

import logging
import re
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import text

from tests.api.booking import PHONE, Desk, desk
from tests.api.conftest import NOW
from tests.fakes.clock import FakeClock
from tests.fakes.email import FakeEmail
from tests.fakes.messaging import FakeMessaging
from tests.integration import factories

__all__ = ["desk"]

EMAIL = "ana@example.eu"


async def request_code(
    api: httpx.AsyncClient, desk: Desk, channel: str = "sms", **contact: str
) -> httpx.Response:
    body = {"channel": channel, **(contact or {"phone": PHONE})}
    return await api.post("/v1/client-verifications", json=body, headers=desk.tenant.headers())


async def check(
    api: httpx.AsyncClient, desk: Desk, verification_id: str, code: str
) -> httpx.Response:
    return await api.post(
        f"/v1/client-verifications/{verification_id}/check",
        json={"code": code},
        headers=desk.tenant.headers(),
    )


def sent_code(text_: str) -> str:
    found = re.search(r"\b(\d{6})\b", text_)
    assert found, text_
    return found.group(1)


@pytest.fixture
async def client_id(desk: Desk) -> str:
    created = await factories.create_client(
        desk.conn, desk.tenant.company_id, phone_e164=PHONE, email=EMAIL
    )
    return str(created)


async def test_T_P4_10_code_sent_by_sms_and_right_code_returns_client_token(
    api: httpx.AsyncClient, desk: Desk, client_id: str, messaging: FakeMessaging
) -> None:
    response = await request_code(api, desk)

    assert response.status_code == 201, response.text
    body = response.json()
    assert set(body) == {"id", "expires_at"}
    assert body["expires_at"] == "2026-03-02T09:10:00Z"
    [sms] = messaging.sent
    assert (sms.channel, sms.to) == ("sms", PHONE)
    code = sent_code(sms.text)

    response = await check(api, desk, body["id"], code)

    assert response.status_code == 200, response.text
    token = response.json()
    assert token["client_id"] == client_id
    assert token["client_token"].startswith("ctk_")
    assert token["expires_at"] == "2026-03-02T10:00:00Z"
    row = (
        await desk.conn.execute(
            text("SELECT * FROM client_verifications WHERE id = :id"), {"id": body["id"]}
        )
    ).one()
    assert row.verified_at == NOW
    assert code.encode() not in row.code_hash  # only a hash is stored
    stored = await desk.conn.scalar(text("SELECT count(*) FROM client_tokens"))
    assert stored == 1
    secret = token["client_token"].encode()
    hashes = (await desk.conn.execute(text("SELECT token_hash FROM client_tokens"))).scalars()
    assert all(secret not in h for h in hashes)


async def test_T_P4_10_code_by_whatsapp_and_email(
    api: httpx.AsyncClient,
    desk: Desk,
    client_id: str,
    messaging: FakeMessaging,
    email: FakeEmail,
) -> None:
    assert (await request_code(api, desk, "whatsapp")).status_code == 201
    assert (await request_code(api, desk, "email", email=EMAIL)).status_code == 201

    [whatsapp] = messaging.sent
    assert (whatsapp.channel, whatsapp.to, whatsapp.template) == (
        "whatsapp",
        PHONE,
        "verification_code",
    )
    assert re.fullmatch(r"\d{6}", whatsapp.variables["code"])
    [mail] = email.sent
    assert mail.to == EMAIL
    sent_code(mail.body)


async def test_T_P4_10_unknown_client_gets_an_identical_response(
    api: httpx.AsyncClient, desk: Desk, client_id: str, messaging: FakeMessaging
) -> None:
    known = await request_code(api, desk)
    unknown = await request_code(api, desk, phone="+40729999999")

    assert unknown.status_code == known.status_code == 201
    assert set(unknown.json()) == set(known.json())
    assert unknown.json()["expires_at"] == known.json()["expires_at"]
    assert unknown.json()["id"] != known.json()["id"]
    assert len(messaging.sent) == 1  # nothing sent to the unknown number
    response = await check(api, desk, unknown.json()["id"], "123456")
    assert response.status_code == 422
    assert response.json()["code"] == "code_invalid"


async def test_T_P4_10_five_wrong_codes_lock_the_verification(
    api: httpx.AsyncClient, desk: Desk, client_id: str, messaging: FakeMessaging
) -> None:
    verification = (await request_code(api, desk)).json()["id"]
    code = sent_code(messaging.sent[0].text)
    wrong = f"{(int(code) + 1) % 10**6:06d}"

    for _ in range(5):
        response = await check(api, desk, verification, wrong)
        assert response.status_code == 422, response.text
        assert response.json()["code"] == "code_invalid"

    locked = await check(api, desk, verification, code)
    assert locked.status_code == 422
    assert locked.json()["code"] == "code_invalid"
    attempts = await desk.conn.scalar(
        text("SELECT attempts FROM client_verifications WHERE id = :id"), {"id": verification}
    )
    assert attempts == 5


async def test_T_P4_10_expired_code_returns_code_expired(
    api: httpx.AsyncClient,
    desk: Desk,
    client_id: str,
    messaging: FakeMessaging,
    clock: FakeClock,
) -> None:
    verification = (await request_code(api, desk)).json()["id"]
    clock.advance(timedelta(minutes=10))

    response = await check(api, desk, verification, sent_code(messaging.sent[0].text))

    assert response.status_code == 422
    assert response.json()["code"] == "code_expired"


async def test_T_P4_10_a_code_works_once(
    api: httpx.AsyncClient, desk: Desk, client_id: str, messaging: FakeMessaging
) -> None:
    verification = (await request_code(api, desk)).json()["id"]
    code = sent_code(messaging.sent[0].text)
    assert (await check(api, desk, verification, code)).status_code == 200

    again = await check(api, desk, verification, code)

    assert again.status_code == 422
    assert again.json()["code"] == "code_invalid"


async def test_T_P4_10_channel_needs_the_matching_contact(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    for channel, contact in (("sms", {"email": EMAIL}), ("email", {"phone": PHONE})):
        response = await request_code(api, desk, channel, **contact)
        assert response.status_code == 422, response.text
        assert response.json()["code"] == "invalid_request"


async def test_T_P4_10_failed_delivery_still_gets_the_same_response(
    api: httpx.AsyncClient, desk: Desk, client_id: str, messaging: FakeMessaging
) -> None:
    messaging.fail("sms")

    response = await request_code(api, desk)

    assert response.status_code == 201
    assert set(response.json()) == {"id", "expires_at"}


async def test_T_P4_10_codes_and_tokens_are_never_logged(
    api: httpx.AsyncClient,
    desk: Desk,
    client_id: str,
    messaging: FakeMessaging,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    messaging.fail("sms")
    await request_code(api, desk)
    messaging.fail()
    verification = (await request_code(api, desk)).json()["id"]
    code = sent_code(messaging.sent[-1].text)
    token = (await check(api, desk, verification, code)).json()["client_token"]

    assert code not in caplog.text
    assert token not in caplog.text
    assert PHONE not in caplog.text


async def test_T_P5_01_code_rendered_from_the_company_template(
    api: httpx.AsyncClient,
    desk: Desk,
    client_id: str,
    messaging: FakeMessaging,
    email: FakeEmail,
) -> None:
    template = {
        "key": "verification_code",
        "channel": "sms",
        "language": "ro",
        "body": "{{company}}: codul tau este {{code}}, valabil {{code_minutes}} minute.",
    }
    saved = await api.put("/v1/message-templates", json=template, headers=desk.tenant.headers())
    assert saved.status_code == 200, saved.text

    assert (await request_code(api, desk)).status_code == 201
    [sms] = messaging.sent
    assert re.fullmatch(r".+: codul tau este \d{6}, valabil 10 minute\.", sms.text), sms.text
    assert (await request_code(api, desk, "email", email=EMAIL)).status_code == 201
    [mail] = email.sent  # no email template: the built-in default
    assert "verification code" in mail.subject
    assert sent_code(mail.body)
    rows = await desk.conn.execute(text("SELECT count(*) FROM notifications"))
    assert rows.scalar() == 0  # codes are not kept in the notification log


@pytest.mark.parametrize("known", [True, False])
async def test_BR07_codes_are_rate_limited_per_phone(
    api: httpx.AsyncClient, desk: Desk, clock: FakeClock, known: bool
) -> None:
    """3 codes per contact per 10-minute window, the same for unknown clients (no leak)."""
    if known:
        await factories.create_client(desk.conn, desk.tenant.company_id, phone_e164=PHONE)
    for _ in range(3):
        assert (await request_code(api, desk)).status_code == 201
    limited = await request_code(api, desk)
    assert limited.status_code == 429
    assert limited.json()["code"] == "rate_limited"
    assert 0 < int(limited.headers["Retry-After"]) <= 600
    other = await request_code(api, desk, phone="+40722222222")
    assert other.status_code == 201  # another phone has its own window
    clock.advance(timedelta(minutes=10))
    assert (await request_code(api, desk)).status_code == 201
