"""T-P8-12: inbound WhatsApp/SMS start or continue a conversation; reminder replies still go
to Flow B; replies to a waitlist offer accept or decline it (SPEC 10.2 Inbound, Phase 8).

A message without a reminder thread, open session or open offer starts a session in the
company where the phone is a known client with the latest activity; unknown phones are
ignored. Replies go back on the channel the client wrote from, quick replies as numbers.
"""

import uuid
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from appointments.services.inbound import turn_text
from appointments.services.notices import Notices
from appointments.services.sessions import TurnResult
from appointments.services.waitlist import Waitlist
from appointments.worker.runner import Worker
from tests.api.booking import PHONE, TUESDAY, Desk, desk, local
from tests.api.conftest import PUBLIC_BASE_URL
from tests.api.conversation import CARDIO, understood
from tests.api.test_inbound import MESSAGES, post_twilio, reminded, signed
from tests.api.test_waitlist import cancel, joined
from tests.fakes.chat_model import FakeChatModelFactory
from tests.fakes.clock import FakeClock
from tests.fakes.messaging import FakeMessaging
from tests.fakes.random import FakeRandomSource
from tests.integration import factories

__all__ = ["desk", "reminded"]


@pytest.fixture
def waitlist(clock: FakeClock) -> Waitlist:
    return Waitlist(clock, FakeRandomSource(seed=7), Notices(PUBLIC_BASE_URL))


async def inbound(
    api: httpx.AsyncClient, body: str, phone: str = PHONE, channel: str = "whatsapp", **extra: str
) -> None:
    sender = f"whatsapp:{phone}" if channel == "whatsapp" else phone
    form = {"From": sender, "Body": body, "MessageSid": f"SM{uuid.uuid4().hex[:8]}", **extra}
    response = await post_twilio(api, MESSAGES, form, signed(MESSAGES, form))
    assert response.status_code == 204, response.text


async def _sessions(desk: Desk) -> list[Any]:
    rows = await desk.conn.execute(
        text("SELECT * FROM sessions WHERE company_id = :c ORDER BY started_at"),
        {"c": desk.tenant.company_id},
    )
    return list(rows)


def test_T_P8_12_numbered_slots_name_each_resource_once() -> None:
    labels = [
        {"id": "slot:0", "label": "2026-03-03 09:00", "group": "Dr. Ionescu"},
        {"id": "slot:1", "label": "2026-03-03 09:30", "group": "Dr. Ionescu"},
        {"id": "slot:2", "label": "2026-03-03 09:00", "group": "Dr. Popescu"},
        {"id": "waitlist:join", "label": "Join the waitlist"},
    ]
    state: Any = {"labels": labels}
    turn = TurnResult({}, state, ["Free times:"], "Europe/Bucharest")
    assert turn_text(turn) == (
        "Free times:\n\n"
        "Dr. Ionescu\n1. 2026-03-03 09:00\n2. 2026-03-03 09:30\n\n"
        "Dr. Popescu\n3. 2026-03-03 09:00\n\n"
        "4. Join the waitlist"
    )


@pytest.fixture
async def known(desk: Desk) -> uuid.UUID:
    """The phone is a client of the company (no reminder, no session)."""
    await desk.set_service(name=CARDIO)
    return await factories.create_client(
        desk.conn, desk.tenant.company_id, phone_e164=PHONE, language="en"
    )


async def test_T_P8_12_whatsapp_message_starts_a_session_and_books(
    api: httpx.AsyncClient,
    desk: Desk,
    known: uuid.UUID,
    messaging: FakeMessaging,
    chat_models: FakeChatModelFactory,
) -> None:
    chat_models.for_node_model("understand_message").script(understood(service_text="cardio"))

    await inbound(api, "cardio please")

    (session,) = await _sessions(desk)
    assert (session.channel, session.status, session.client_id) == ("whatsapp", "open", known)
    reply = messaging.sent[-1]
    assert (reply.channel, reply.to, reply.template) == ("whatsapp", PHONE, None)
    assert "Free times for" in reply.text
    assert "\nDr. Popescu\n1. 2026-03-03 09:00\n" in reply.text

    await inbound(api, "1")  # the first slot
    assert "Please confirm" in messaging.sent[-1].text
    await inbound(api, "1")  # confirm

    booked = await desk.conn.execute(
        text("SELECT status, created_via, session_id FROM appointments WHERE company_id = :c"),
        {"c": desk.tenant.company_id},
    )
    (row,) = list(booked)
    assert (row.status, row.created_via, row.session_id) == ("booked", "whatsapp", session.id)
    assert "Booked!" in messaging.sent[-1].text
    (closed,) = await _sessions(desk)
    assert closed.status == "closed"
    messages = await desk.conn.scalars(
        text("SELECT content FROM messages WHERE session_id = :s ORDER BY created_at, seq"),
        {"s": session.id},
    )
    assert list(messages)[1] == "cardio please"


async def test_T_P8_12_sms_session_replies_by_sms(
    api: httpx.AsyncClient, desk: Desk, known: uuid.UUID, messaging: FakeMessaging
) -> None:
    await inbound(api, "salut", channel="sms")
    (session,) = await _sessions(desk)
    assert session.channel == "sms"
    assert messaging.sent[-1].channel == "sms"


async def test_T_P8_12_whatsapp_session_counts_as_verified(
    api: httpx.AsyncClient,
    desk: Desk,
    known: uuid.UUID,
    messaging: FakeMessaging,
    chat_models: FakeChatModelFactory,
) -> None:
    await desk.booked(local(TUESDAY + timedelta(days=7), 10), known)
    chat_models.for_node_model("understand_message").script(understood(service_text="cardio"))
    await inbound(api, "cardio")
    assert "You already have" in messaging.sent[-1].text


async def test_T_P8_12_unknown_phone_is_ignored(
    api: httpx.AsyncClient, desk: Desk, known: uuid.UUID, messaging: FakeMessaging
) -> None:
    await inbound(api, "hello", phone="+40721999888")
    assert await _sessions(desk) == []
    assert messaging.sent == []


async def test_T_P8_12_latest_company_of_the_phone_wins(
    api: httpx.AsyncClient,
    desk: Desk,
    known: uuid.UUID,
    tenant_b: Any,
    clock: FakeClock,
) -> None:
    await factories.create_service(tenant_b.conn, tenant_b.company_id)
    await factories.create_client(
        tenant_b.conn,
        tenant_b.company_id,
        phone_e164=PHONE,
        last_activity_at=clock.now() - timedelta(days=1),
    )
    await desk.conn.execute(
        text("UPDATE clients SET last_activity_at = :t WHERE id = :id"),
        {"t": clock.now() - timedelta(days=30), "id": known},
    )
    await inbound(api, "hello")
    assert await _sessions(desk) == []
    others = await desk.conn.scalar(
        text("SELECT count(*) FROM sessions WHERE company_id = :c"), {"c": tenant_b.company_id}
    )
    assert others == 1


async def test_T_P8_12_suspended_company_starts_nothing(
    api: httpx.AsyncClient, desk: Desk, known: uuid.UUID, messaging: FakeMessaging
) -> None:
    await desk.conn.execute(
        text(
            "UPDATE companies SET status = 'suspended', suspended_at = now(), "
            "suspended_reason = 'test' WHERE id = :c"
        ),
        {"c": desk.tenant.company_id},
    )
    await inbound(api, "hello")
    assert await _sessions(desk) == []
    assert messaging.sent == []


async def test_T_P8_12_open_session_is_continued(
    api: httpx.AsyncClient,
    desk: Desk,
    known: uuid.UUID,
    chat_models: FakeChatModelFactory,
) -> None:
    chat_models.for_node_model("understand_message").script(
        understood(intent="other"), understood(service_text="cardio")
    )
    await inbound(api, "salut")
    await inbound(api, "cardio")
    (session,) = await _sessions(desk)
    assert session.turns == 1


async def test_T_P8_12_message_while_the_session_is_busy_is_ignored(
    api: httpx.AsyncClient,
    desk: Desk,
    known: uuid.UUID,
    messaging: FakeMessaging,
    clock: FakeClock,
    chat_models: FakeChatModelFactory,
) -> None:
    chat_models.for_node_model("understand_message").script(understood(intent="other"))
    await inbound(api, "salut")
    (session,) = await _sessions(desk)
    assert session.status == "open"
    await desk.conn.execute(
        text("UPDATE sessions SET turn_started_at = :t WHERE id = :s"),
        {"t": clock.now(), "s": session.id},
    )
    sent = len(messaging.sent)

    await inbound(api, "cardio")  # a second message while the first turn runs

    (busy,) = await _sessions(desk)  # no second session started
    assert busy.turns == 0
    assert len(messaging.sent) == sent  # nothing sent: the running turn answers


async def test_T_P8_12_reminder_reply_goes_to_flow_b_not_a_session(
    api: httpx.AsyncClient, desk: Desk, reminded: dict[str, Any]
) -> None:
    await inbound(api, "1", channel="sms")
    assert (await desk.row(reminded["id"])).status == "confirmed"
    assert await _sessions(desk) == []


async def test_T_P8_12_button_reply_goes_to_flow_b_even_with_an_open_session(
    api: httpx.AsyncClient, desk: Desk, reminded: dict[str, Any]
) -> None:
    key = await desk.tenant.api_key(("conversation",))
    started = await api.post(
        "/v1/sessions",
        json={"channel": "whatsapp", "client": {"phone": PHONE}},
        headers={"Authorization": f"Bearer {key}"},
    )
    assert started.status_code == 201
    payload = f"confirm:{reminded['reference_code']}"
    await inbound(api, "Confirm", ButtonPayload=payload)
    assert (await desk.row(reminded["id"])).status == "confirmed"
    (session,) = await _sessions(desk)
    assert session.turns == 0


# --- Waitlist offer replies -------------------------------------------------------------------


@pytest.fixture
async def offered(api: httpx.AsyncClient, desk: Desk, worker: Worker) -> str:
    """An open waitlist offer sent to PHONE for Tuesday 09:30."""
    await joined(api, desk)
    appointment_id = await desk.booked(local(TUESDAY, 9, 30))
    await cancel(api, desk, appointment_id)
    offer_id = await desk.conn.scalar(text("SELECT id FROM waitlist_offers WHERE status = 'open'"))
    await worker.run_once()  # sends the offer
    return str(offer_id)


async def _offer_status(desk: Desk, offer_id: str) -> str:
    status: str = await desk.conn.scalar(
        text("SELECT status FROM waitlist_offers WHERE id = :o"), {"o": offer_id}
    )
    return status


@pytest.mark.parametrize("answer", ["1", "Da", "accept"])
async def test_T_P8_12_offer_accepted_by_reply(
    api: httpx.AsyncClient, desk: Desk, offered: str, answer: str
) -> None:
    await inbound(api, answer, channel="sms")
    assert await _offer_status(desk, offered) == "accepted"
    assert await _sessions(desk) == []


async def test_T_P8_12_offer_declined_by_button(
    api: httpx.AsyncClient, desk: Desk, offered: str
) -> None:
    await inbound(api, "No", ButtonPayload=f"decline:{offered}")
    assert await _offer_status(desk, offered) == "declined"


async def test_T_P8_12_offer_gone_is_explained(
    api: httpx.AsyncClient, desk: Desk, offered: str, clock: FakeClock, messaging: FakeMessaging
) -> None:
    await desk.conn.execute(
        text("UPDATE waitlist_offers SET expires_at = :t WHERE id = :o"),
        {"t": clock.now() - timedelta(minutes=1), "o": offered},
    )
    await desk.conn.execute(
        text("UPDATE clients SET language = 'en' WHERE phone_e164 = :p"), {"p": PHONE}
    )
    await inbound(api, "2", channel="sms")
    assert "no longer" in messaging.sent[-1].text


async def test_T_P8_12_other_text_with_an_open_offer_starts_a_session(
    api: httpx.AsyncClient, desk: Desk, offered: str
) -> None:
    await inbound(api, "what time is it?", channel="sms")
    assert await _offer_status(desk, offered) == "open"
    assert len(await _sessions(desk)) == 1
