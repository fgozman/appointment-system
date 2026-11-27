"""Conversation API and booking conversation (SPEC 10.2 Conversation, Flow A, 12.1):
T-P8-05 .. T-P8-08.

Monday 2 March 2026 09:00 UTC (11:00 Bucharest); the desk works Tuesdays 09:00-12:00 local.
"""

import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import text

from tests.api.booking import PHONE, TUESDAY, Desk, desk, local, utc
from tests.api.conversation import Chat, reply_ids, text_of, understood
from tests.fakes.chat_model import FakeChatModelFactory
from tests.integration import factories

__all__ = ["desk"]

CARDIO = "Consultație cardiologie"


@pytest.fixture
async def chat(api: Any, desk: Desk, chat_models: FakeChatModelFactory) -> Chat:
    await desk.set_service(name=CARDIO)
    key = await desk.tenant.api_key(("conversation",))
    return Chat(api, desk, chat_models, key)


async def _rows(desk: Desk, sql: str, **params: Any) -> list[Any]:
    result = await desk.conn.execute(text(sql), {"c": desk.tenant.company_id, **params})
    return list(result)


async def _appointments(desk: Desk) -> list[Any]:
    return await _rows(desk, "SELECT * FROM appointments WHERE company_id = :c ORDER BY period")


# --- T-P8-05: Flow A happy path ---------------------------------------------------------------


async def test_T_P8_05_flow_a_happy_path_books_and_notifies(chat: Chat, desk: Desk) -> None:
    greeting = await chat.start(language="en", consents=["sms"])
    assert greeting["session"]["status"] == "open"
    assert greeting["session"]["channel"] == "chat"
    company = (await _rows(desk, "SELECT name FROM companies WHERE id = :c"))[0].name
    assert company in text_of(greeting)
    assert f"service:{desk.service_id}" in reply_ids(greeting)

    found = await chat.say(
        "cardiology tomorrow morning",
        understood(service_text="cardiology", date_phrase="tomorrow", part_of_day="morning"),
    )
    assert found["time_zone"] == "Europe/Bucharest"
    assert found["fee"] == {"amount": "150.00", "currency": "RON", "kind": "price"}
    starts = [utc(s["start"]) for s in found["slots"]]
    assert starts == [local(TUESDAY, 9, m) for m in (0, 30)] + [
        local(TUESDAY, h, m) for h in (10, 11) for m in (0, 30)
    ]
    assert found["slots"][0]["resource_name"] == "Dr. Popescu"
    assert "Europe/Bucharest" in text_of(found)
    assert reply_ids(found)[: len(starts)] == [s["quick_reply_id"] for s in found["slots"]]

    summary = await chat.pick(found["slots"][1]["quick_reply_id"])
    assert summary["summary"]["service"] == CARDIO
    assert summary["summary"]["resource"] == "Dr. Popescu"
    assert utc(summary["summary"]["start"]) == local(TUESDAY, 9, 30)
    assert summary["summary"]["fee"] == {"amount": "150.00", "currency": "RON", "kind": "price"}
    assert summary["summary"]["cancellation_cutoff_minutes"] == 120
    assert reply_ids(summary) == ["confirm", "change"]
    (hold,) = await _appointments(desk)
    assert (hold.status, hold.created_via, str(hold.session_id)) == (
        "held",
        "chat",
        chat.session_id,
    )

    done = await chat.pick("confirm")
    appointment = done["appointment"]
    assert appointment["status"] == "booked"
    assert appointment["reference_code"] in text_of(done)
    assert done["session"]["status"] == "closed"
    assert done["quick_replies"] == []
    (booked,) = await _appointments(desk)
    assert (booked.status, str(booked.id)) == ("booked", appointment["id"])
    notes = await _rows(desk, "SELECT * FROM notifications WHERE appointment_id = :a", a=booked.id)
    assert [(n.template_key, n.channel, n.recipient) for n in notes] == [
        ("booking_confirmed", "sms", PHONE)
    ]
    assert len(await _rows(desk, "SELECT * FROM reminders WHERE appointment_id = :a", a=booked.id))


async def test_T_P8_05_quick_reply_service_and_required_fields(chat: Chat, desk: Desk) -> None:
    required = (
        '[{"key": "patient_name", "label": "Patient name", "type": "text", "sensitive": false}]'
    )
    await desk.conn.execute(
        text("UPDATE services SET required_fields = CAST(:f AS jsonb) WHERE id = :s"),
        {"f": required, "s": desk.service_id},
    )
    await chat.start(language="en")
    asked = await chat.pick(f"service:{desk.service_id}")
    assert "Patient name" in text_of(asked)
    found = await chat.send(text="Ana Maria Pop")  # a field answer, not for the model
    assert chat.models.prompts() == []
    assert found["slots"]
    await chat.pick(found["slots"][0]["quick_reply_id"])
    done = await chat.pick("confirm")
    (booked,) = await _appointments(desk)
    assert booked.booking_data == {"patient_name": "Ana Maria Pop"}
    assert done["appointment"]["status"] == "booked"


async def test_T_P8_05_several_resources_offer_a_choice(chat: Chat, desk: Desk) -> None:
    other = await desk.resource("Dr. Ionescu")
    await chat.start(language="en")
    asked = await chat.say("cardiologie", understood(service_text="cardiologie"))
    assert reply_ids(asked) == [f"resource:{other}", f"resource:{desk.resource_id}", "resource:any"]
    one = await chat.pick(f"resource:{other}")
    assert {s["resource_id"] for s in one["slots"]} == {str(other)}


async def test_T_P8_05_named_resource_is_matched(chat: Chat, desk: Desk) -> None:
    await desk.resource("Dr. Ionescu")
    await chat.start(language="en")
    found = await chat.say(
        "cardio with Popescu", understood(service_text="cardio", resource_text="Popescu")
    )
    assert {s["resource_id"] for s in found["slots"]} == {str(desk.resource_id)}


async def test_T_P8_05_change_at_summary_releases_the_hold(chat: Chat, desk: Desk) -> None:
    await chat.start(language="en")
    found = await chat.say("cardio", understood(service_text="cardio"))
    await chat.pick(found["slots"][0]["quick_reply_id"])
    again = await chat.pick("change")
    (released,) = await _appointments(desk)
    assert released.status == "expired"
    assert utc(again["slots"][0]["start"]) == local(TUESDAY, 9)


async def test_T_P8_05_ambiguous_service_lists_the_candidates(chat: Chat, desk: Desk) -> None:
    second = await factories.create_service(
        desk.conn, desk.tenant.company_id, name="Consultație ORL"
    )
    await chat.start(language="en")
    asked = await chat.say("consultatie", understood(service_text="consultatie"))
    assert set(reply_ids(asked)) == {f"service:{desk.service_id}", f"service:{second}"}
    assert asked["slots"] == []


async def test_T_P8_05_session_read_close_and_closed_session(chat: Chat, desk: Desk) -> None:
    await chat.start(language="en")
    found = await chat.say("cardio", understood(service_text="cardio"))
    await chat.pick(found["slots"][0]["quick_reply_id"])

    closed = await chat.api.post(f"/v1/sessions/{chat.session_id}/close", headers=chat.headers)
    assert closed.status_code == 200
    assert closed.json()["status"] == "closed"
    (hold,) = await _appointments(desk)
    assert hold.status == "expired"
    again = await chat.api.post(f"/v1/sessions/{chat.session_id}/close", headers=chat.headers)
    assert again.status_code == 200

    late = await chat.send(expect=409, text="hello")
    assert late["code"] == "session_closed"

    staff = desk.tenant.headers(("staff",), sub=await desk.tenant.add_user(("staff",)))
    read = await chat.api.get(f"/v1/sessions/{chat.session_id}", headers=staff)
    assert read.status_code == 200
    session = read.json()
    assert session["status"] == "closed"
    assert [m["role"] for m in session["messages"]] == [
        "assistant",
        "client",
        "assistant",
        "client",
        "assistant",
    ]
    assert session["messages"][1]["content"] == "cardio"


async def test_T_P8_05_unknown_quick_reply_is_invalid(chat: Chat) -> None:
    await chat.start(language="en")
    problem = await chat.send(expect=422, quick_reply_id="slot:0")
    assert problem["code"] == "invalid_request"


async def test_T_P8_05_scopes_and_tenancy(chat: Chat, desk: Desk, tenant_b: Any) -> None:
    await chat.start(language="en")
    booking_only = await desk.tenant.api_key(("booking",))
    response = await chat.api.post(
        "/v1/sessions",
        json={"channel": "chat", "client": {"phone": PHONE}},
        headers={"Authorization": f"Bearer {booking_only}"},
    )
    assert response.json()["code"] == "insufficient_scope"
    other = await tenant_b.api_key(("conversation",))
    hidden = await chat.api.get(
        f"/v1/sessions/{chat.session_id}", headers={"Authorization": f"Bearer {other}"}
    )
    assert hidden.status_code == 404
    unknown = await chat.api.get(f"/v1/sessions/{uuid.uuid4()}", headers=chat.headers)
    assert unknown.status_code == 404


async def test_BR15_blocked_client_cannot_start_a_session(chat: Chat, desk: Desk) -> None:
    client_id = await factories.create_client(desk.conn, desk.tenant.company_id, phone_e164=PHONE)
    for week in range(4):
        await desk.booked(
            local(TUESDAY, 9) - timedelta(days=7 * (week + 1)),
            client_id,
            status="no_show",
        )
    problem = await chat.start(expect=422, language="en")
    assert problem["code"] == "client_restricted"


# --- T-P8-06: A1 no availability → waitlist -------------------------------------------------


async def test_T_P8_06_no_availability_offers_nearest_and_waitlist(chat: Chat, desk: Desk) -> None:
    await chat.start(language="en", consents=["sms"])
    asked = await chat.say(
        "cardio on Wednesday", understood(service_text="cardio", date_phrase="Wednesday")
    )
    assert "waitlist:join" in reply_ids(asked)
    assert utc(asked["slots"][0]["start"]) == local(TUESDAY, 9)  # nearest other date

    joined = await chat.pick("waitlist:join")
    entries = await _rows(desk, "SELECT * FROM waitlist_entries WHERE company_id = :c")
    assert len(entries) == 1
    (entry,) = entries
    wednesday = TUESDAY + timedelta(days=1)
    assert (entry.wanted.lower, entry.wanted.upper) == (
        local(wednesday, 0),
        local(wednesday + timedelta(days=1), 0),
    )
    assert entry.service_id == desk.service_id
    assert joined["session"]["status"] == "closed"
    notes = await _rows(desk, "SELECT template_key FROM notifications WHERE company_id = :c")
    assert [n.template_key for n in notes] == ["waitlist_joined"]


async def test_T_P8_06_nothing_free_at_all_offers_only_the_waitlist(chat: Chat, desk: Desk) -> None:
    await desk.set_service(max_horizon_days=7)
    for minutes in range(0, 180, 30):
        await desk.booked(local(TUESDAY, 9 + minutes // 60, minutes % 60))
    await chat.start(language="en")
    asked = await chat.say("cardio", understood(service_text="cardio"))
    assert asked["slots"] == []
    assert reply_ids(asked) == ["waitlist:join", "waitlist:no"]
    declined = await chat.pick("waitlist:no")
    assert declined["session"]["status"] == "open"
    assert await _rows(desk, "SELECT * FROM waitlist_entries WHERE company_id = :c") == []


# --- T-P8-07: A2 slot lost at commit → alternatives -----------------------------------------


async def test_T_P8_07_hold_lost_at_commit_shows_alternatives(chat: Chat, desk: Desk) -> None:
    await chat.start(language="en")
    found = await chat.say("cardio", understood(service_text="cardio"))
    await chat.pick(found["slots"][0]["quick_reply_id"])
    (hold,) = await _appointments(desk)
    # The hold runs out and another client takes the slot before the confirmation.
    await desk.conn.execute(
        text("UPDATE appointments SET status = 'expired' WHERE id = :id"), {"id": hold.id}
    )
    await desk.booked(local(TUESDAY, 9))

    sorry = await chat.pick("confirm")
    assert sorry["appointment"] is None
    assert "sorry" in text_of(sorry).lower()
    assert utc(sorry["slots"][0]["start"]) == local(TUESDAY, 9, 30)
    assert sorry["session"]["status"] == "open"

    summary = await chat.pick(sorry["slots"][0]["quick_reply_id"])
    assert utc(summary["summary"]["start"]) == local(TUESDAY, 9, 30)
    done = await chat.pick("confirm")
    assert done["appointment"]["status"] == "booked"


async def test_T_P8_07_slot_taken_when_holding_shows_alternatives(chat: Chat, desk: Desk) -> None:
    await chat.start(language="en")
    found = await chat.say("cardio", understood(service_text="cardio"))
    await desk.booked(local(TUESDAY, 9))  # taken between the list and the pick
    sorry = await chat.pick(found["slots"][0]["quick_reply_id"])
    assert sorry["summary"] is None
    assert "sorry" in text_of(sorry).lower()
    assert utc(sorry["slots"][0]["start"]) == local(TUESDAY, 9, 30)


# --- T-P8-08: A4 answers only from FAQ content ----------------------------------------------


async def _faq(desk: Desk, question: str, answer: str, language: str = "en") -> None:
    await desk.conn.execute(
        text(
            "INSERT INTO faq_entries (company_id, question, answer, language) "
            "VALUES (:c, :q, :a, :l)"
        ),
        {"c": desk.tenant.company_id, "q": question, "a": answer, "l": language},
    )


async def test_T_P8_08_answer_comes_from_the_faq_passed_to_the_node(
    chat: Chat, desk: Desk, tenant_b: Any
) -> None:
    await _faq(desk, "Is there parking?", "Free parking behind the clinic.")
    await _faq(desk, "Do you take cards?", "Yes, all major cards.")
    await factories.create_service(tenant_b.conn, tenant_b.company_id)
    await tenant_b.conn.execute(
        text(
            "INSERT INTO faq_entries (company_id, question, answer, language) "
            "VALUES (:c, 'Secret?', 'Other company answer', 'en')"
        ),
        {"c": tenant_b.company_id},
    )
    await chat.start(language="en")
    # Entries are numbered in question order: 1. cards, 2. parking.
    chat.models.for_node_model("answer_question").script({"faq_number": 2})

    answered = await chat.say("can I park there?", understood(intent="question"))

    assert "Free parking behind the clinic." in text_of(answered)
    prompt = chat.models.nodes["answer_question"].calls[0]
    assert "2. Q: Is there parking?" in prompt.system
    assert "Yes, all major cards." in prompt.system
    assert "Other company answer" not in prompt.system
    assert prompt.user == "can I park there?"
    assert f"service:{desk.service_id}" in reply_ids(answered)  # back to the step


async def test_T_P8_08_no_matching_faq_is_not_invented(chat: Chat, desk: Desk) -> None:
    await _faq(desk, "Is there parking?", "Free parking behind the clinic.")
    await chat.start(language="en")
    found = await chat.say("cardio", understood(service_text="cardio"))
    chat.models.for_node_model("answer_question").script({"faq_number": None})

    answered = await chat.say("do you do X-rays?", understood(intent="question"))

    assert "parking" not in text_of(answered).lower()
    assert "don't have" in text_of(answered)
    assert [s["start"] for s in answered["slots"]] == [s["start"] for s in found["slots"]]


async def test_T_P8_08_without_faq_entries_no_model_is_asked(chat: Chat) -> None:
    await chat.start(language="en")
    answered = await chat.say("is there parking?", understood(intent="question"))
    assert "don't have" in text_of(answered)
    assert "answer_question" not in chat.models.nodes


async def test_T_P8_05_start_with_idempotency_key_replays(chat: Chat, desk: Desk) -> None:
    key = str(uuid.uuid4())
    body = {"channel": "chat", "client": {"phone": PHONE}, "language": "en"}
    headers = {**chat.headers, "Idempotency-Key": key}
    first = await chat.api.post("/v1/sessions", json=body, headers=headers)
    again = await chat.api.post("/v1/sessions", json=body, headers=headers)
    assert first.status_code == again.status_code == 201
    assert again.json() == first.json()
    assert len(await _rows(desk, "SELECT id FROM sessions WHERE company_id = :c")) == 1
    other = await chat.api.post("/v1/sessions", json={**body, "language": "ro"}, headers=headers)
    assert other.json()["code"] == "idempotency_mismatch"


async def test_T_P8_05_facts_from_the_message_and_a_typed_confirmation(
    chat: Chat, desk: Desk
) -> None:
    fields = (
        '[{"key": "reason", "label": "Reason", "type": "text", "sensitive": false},'
        ' {"key": "cnp", "label": "Personal ID", "type": "text", "sensitive": true}]'
    )
    await desk.conn.execute(
        text("UPDATE services SET required_fields = CAST(:f AS jsonb) WHERE id = :s"),
        {"f": fields, "s": desk.service_id},
    )
    await desk.conn.execute(
        text("UPDATE resources SET capacity = 3, seats = 4 WHERE id = :r"), {"r": desk.resource_id}
    )
    await chat.start(language="en")
    asked = await chat.say(
        "cardio for 2, checkup",
        understood(
            service_text="cardio",
            party_size=2,
            booking_fields={"reason": "checkup", "cnp": "1900101123456", "other": "x"},
        ),
    )
    assert "Personal ID" in text_of(asked)  # a sensitive field is always asked directly
    found = await chat.send(text="1900101123456")
    summary = await chat.pick(found["slots"][0]["quick_reply_id"])
    assert summary["summary"] is not None
    done = await chat.say("yes, book it", understood(reply_choice="confirm"))
    assert done["appointment"]["status"] == "booked"
    (booked,) = await _appointments(desk)
    assert booked.party_size == 2
    assert booked.booking_data == {"reason": "checkup", "cnp": "1900101123456"}
    session = (await chat.api.get(f"/v1/sessions/{chat.session_id}", headers=chat.headers)).json()
    contents = [m["content"] for m in session["messages"]]
    assert "1900101123456" not in contents
    assert "[sensitive]" in contents


async def test_T_P8_05_unknown_service_is_not_understood(chat: Chat) -> None:
    await chat.start(language="en")
    asked = await chat.say("pizza", understood(service_text="pizza"))
    assert "did not understand" in text_of(asked)
    other = await chat.say("hmm", understood(intent="other"))
    assert "did not understand" in text_of(other)


async def test_T_P8_05_refused_commit_is_explained(chat: Chat, desk: Desk) -> None:
    await desk.set_service(max_active_per_client_service=1)
    client_id = await factories.create_client(desk.conn, desk.tenant.company_id, phone_e164=PHONE)
    await desk.booked(local(TUESDAY, 11, 30), client_id)
    await chat.start(language="en")
    found = await chat.say("cardio", understood(service_text="cardio"))
    await chat.pick(found["slots"][0]["quick_reply_id"])
    refused = await chat.pick("confirm")
    assert refused["appointment"] is None
    assert "most active appointments" in text_of(refused)
