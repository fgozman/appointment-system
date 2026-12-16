"""Conversation API and booking conversation (SPEC 10.2 Conversation, Flow A, 12.1):
T-P8-05 .. T-P8-08.

Monday 2 March 2026 09:00 UTC (11:00 Bucharest); the desk works Tuesdays 09:00-12:00 local.
"""

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import text

from appointments.services.sessions import TURN_LEASE
from tests.api.booking import PHONE, TUESDAY, Desk, desk, local, utc
from tests.api.conversation import CARDIO, Chat, chat, reply_ids, text_of, understood
from tests.api.test_appointment_actions import client_token
from tests.integration import factories

__all__ = ["chat", "desk"]


async def _rows(desk: Desk, sql: str, **params: Any) -> list[Any]:
    result = await desk.conn.execute(text(sql), {"c": desk.tenant.company_id, **params})
    return list(result)


async def _appointments(desk: Desk) -> list[Any]:
    return await _rows(desk, "SELECT * FROM appointments WHERE company_id = :c ORDER BY period")


async def _book_out(desk: Desk, day: Any) -> None:
    """Every scheduled time of the day (09:00-12:00) taken by other clients."""
    for minutes in range(0, 180, 30):
        await desk.booked(local(day, 9 + minutes // 60, minutes % 60))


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


async def test_T_P8_05_slots_are_grouped_by_resource(chat: Chat, desk: Desk) -> None:
    await desk.resource("Dr. Ionescu")
    await chat.start(language="en")
    await chat.say("cardiologie", understood(service_text="cardiologie"))
    found = await chat.pick("resource:any")
    names = [s["resource_name"] for s in found["slots"]]
    groups = list(dict.fromkeys(names))
    assert sorted(groups) == ["Dr. Ionescu", "Dr. Popescu"]
    assert names == sorted(names, key=groups.index)  # each resource's times together
    for name in groups:
        starts = [utc(s["start"]) for s in found["slots"] if s["resource_name"] == name]
        assert starts == sorted(starts)
    slot_replies = found["quick_replies"][: len(names)]
    assert [q["id"] for q in slot_replies] == [s["quick_reply_id"] for s in found["slots"]]
    assert [q["group"] for q in slot_replies] == names
    assert slot_replies[0]["label"] == "2026-03-03 09:00"  # the name is not repeated
    assert all(q["group"] is None for q in found["quick_replies"][len(names) :])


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


async def test_T_P8_05_turn_is_counted_and_recorded_before_the_graph_runs(
    chat: Chat, desk: Desk
) -> None:
    """SPEC 12.1 step (1): the locked session counts the turn and records the client's
    message before the graph runs, so a concurrent turn sees the new count."""
    await chat.start(language="en")
    chat.models.for_node_model("understand_message").script(RuntimeError("graph failed"))

    assert (await chat.send(expect=500, text="cardio"))["code"] == "internal_error"

    assert (await _session_row(desk, chat.session_id)).turns == 1
    messages = await _rows(
        desk,
        "SELECT role, content FROM messages WHERE session_id = :s ORDER BY created_at, seq",
        s=chat.session_id,
    )
    assert [tuple(m) for m in messages][-1] == ("client", "cardio")
    assert (await _session_row(desk, chat.session_id)).turn_started_at is None  # released


async def _start_turn(desk: Desk, session_id: str, at: Any) -> None:
    """Another request's turn in progress since `at`."""
    await desk.conn.execute(
        text("UPDATE sessions SET turn_started_at = :t WHERE id = :s"), {"t": at, "s": session_id}
    )


async def test_T_P8_05_message_during_a_running_turn_is_session_busy(
    chat: Chat, desk: Desk, clock: Any
) -> None:
    await chat.start(language="en")
    assert (await _session_row(desk, chat.session_id)).turn_started_at is None
    await _start_turn(desk, chat.session_id, clock.now())

    busy = await chat.send(expect=409, text="cardio")

    assert busy["code"] == "session_busy"
    row = await _session_row(desk, chat.session_id)
    assert (row.turns, row.turn_started_at) == (0, clock.now())
    messages = await _rows(desk, "SELECT 1 FROM messages WHERE role = 'client'")
    assert messages == []  # the refused message is not recorded


async def test_T_P8_05_a_turn_left_running_past_its_lease_no_longer_blocks(
    chat: Chat, desk: Desk, clock: Any
) -> None:
    await chat.start(language="en")
    await _start_turn(desk, chat.session_id, clock.now() - TURN_LEASE)

    found = await chat.say("cardio", understood(service_text="cardio"))

    assert found["session"]["turns"] == 1
    assert (await _session_row(desk, chat.session_id)).turn_started_at is None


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


# --- T-P8-05: another day: the next free day, or a typed day ---------------------------------

NEXT_TUESDAY = TUESDAY + timedelta(days=7)


async def test_T_P8_05_next_free_day_lists_that_days_times(chat: Chat, desk: Desk) -> None:
    await desk.set_service(max_horizon_days=10)  # Tuesdays 3 and 10 March only
    await chat.start(language="en")
    found = await chat.say(
        "cardio tomorrow", understood(service_text="cardio", date_phrase="tomorrow")
    )
    assert reply_ids(found)[-1] == "day:2026-03-10"
    assert "2026-03-10" in found["quick_replies"][-1]["label"]

    later = await chat.pick("day:2026-03-10")

    starts = [utc(s["start"]) for s in later["slots"]]
    assert starts[0] == local(NEXT_TUESDAY, 9)
    assert {s.date() for s in starts} == {local(NEXT_TUESDAY, 9).date()}
    assert not [i for i in reply_ids(later) if i.startswith("day:")]  # nothing later
    summary = await chat.pick(later["slots"][0]["quick_reply_id"])
    assert utc(summary["summary"]["start"]) == local(NEXT_TUESDAY, 9)


async def test_T_P8_05_slot_list_says_another_day_can_be_typed(chat: Chat) -> None:
    await chat.start(language="ro")
    found = await chat.say("cardio", understood(service_text="cardio"))
    assert "altă zi" in text_of(found)
    assert text_of(found).endswith(":")


async def test_T_P8_05_nearest_times_offer_the_day_after_them(chat: Chat, desk: Desk) -> None:
    await chat.start(language="en")
    asked = await chat.say(
        "cardio on Wednesday", understood(service_text="cardio", date_phrase="Wednesday")
    )
    assert "another day" in text_of(asked)
    assert reply_ids(asked)[-1] == "day:2026-03-10"  # Wednesday is closed: no waitlist
    later = await chat.pick("day:2026-03-10")
    assert utc(later["slots"][0]["start"]) == local(NEXT_TUESDAY, 9)
    assert "waitlist:join" not in reply_ids(later)


# --- T-P8-06: A1 no availability → waitlist -------------------------------------------------


async def test_T_P8_06_no_availability_offers_nearest_and_waitlist(chat: Chat, desk: Desk) -> None:
    await _book_out(desk, TUESDAY)
    await chat.start(language="en", consents=["sms"])
    asked = await chat.say(
        "cardio tomorrow", understood(service_text="cardio", date_phrase="tomorrow")
    )
    assert "waitlist:join" in reply_ids(asked)
    assert utc(asked["slots"][0]["start"]) == local(NEXT_TUESDAY, 9)  # nearest other date
    # The quick replies follow the last text: one message leads into times and waitlist.
    (message,) = [m["text"] for m in asked["messages"]]
    assert "waitlist" in message
    assert message.endswith(":")

    joined = await chat.pick("waitlist:join")
    entries = await _rows(desk, "SELECT * FROM waitlist_entries WHERE company_id = :c")
    assert len(entries) == 1
    (entry,) = entries
    assert (entry.wanted.lower, entry.wanted.upper) == (
        local(TUESDAY, 0),
        local(TUESDAY + timedelta(days=1), 0),
    )
    assert entry.service_id == desk.service_id
    assert joined["session"]["status"] == "closed"
    notes = await _rows(desk, "SELECT template_key FROM notifications WHERE company_id = :c")
    assert [n.template_key for n in notes] == ["waitlist_joined"]


async def test_T_P8_06_typed_wish_to_wait_joins_the_waitlist(chat: Chat, desk: Desk) -> None:
    await _book_out(desk, TUESDAY)
    await chat.start(language="ro")
    await chat.say("cardio mâine", understood(service_text="cardio", date_phrase="mâine"))

    joined = await chat.say("O sa astept", understood(intent="other", reply_choice="join_waitlist"))

    assert joined["session"]["status"] == "closed"
    assert "lista de așteptare" in text_of(joined)
    entries = await _rows(desk, "SELECT * FROM waitlist_entries WHERE company_id = :c")
    assert len(entries) == 1


async def test_T_P8_06_typed_no_declines_the_waitlist(chat: Chat, desk: Desk) -> None:
    await _book_out(desk, TUESDAY)
    await chat.start(language="en")
    await chat.say("cardio tomorrow", understood(service_text="cardio", date_phrase="tomorrow"))

    declined = await chat.say("no thanks", understood(intent="other", reply_choice="decline"))

    assert declined["session"]["status"] == "open"
    assert "anything else" in text_of(declined)
    assert await _rows(desk, "SELECT * FROM waitlist_entries WHERE company_id = :c") == []


async def test_T_P8_06_waitlist_choice_without_a_waitlist_offer_is_not_understood(
    chat: Chat, desk: Desk
) -> None:
    await chat.start(language="en")
    found = await chat.say("cardio", understood(service_text="cardio"))
    assert "waitlist:join" not in reply_ids(found)  # free slots: no waitlist offered

    again = await chat.say("I'll wait", understood(intent="other", reply_choice="join_waitlist"))

    assert "did not understand" in text_of(again)
    assert again["slots"] == found["slots"]
    assert await _rows(desk, "SELECT * FROM waitlist_entries WHERE company_id = :c") == []


async def test_T_P8_06_nothing_free_at_all_offers_only_the_waitlist(chat: Chat, desk: Desk) -> None:
    await desk.set_service(max_horizon_days=7)
    await _book_out(desk, TUESDAY)
    await chat.start(language="en")
    asked = await chat.say("cardio", understood(service_text="cardio"))
    assert asked["slots"] == []
    assert reply_ids(asked) == ["waitlist:join", "waitlist:no"]
    assert [m["text"][-1] for m in asked["messages"]] == [".", "."]  # no dangling list
    assert "waitlist?" in text_of(asked)
    declined = await chat.pick("waitlist:no")
    assert declined["session"]["status"] == "open"
    assert await _rows(desk, "SELECT * FROM waitlist_entries WHERE company_id = :c") == []


async def test_T_P8_06_a_closed_day_offers_the_nearest_times_without_a_waitlist(
    chat: Chat, desk: Desk
) -> None:
    await chat.start(language="en")
    asked = await chat.say(
        "cardio on Wednesday", understood(service_text="cardio", date_phrase="Wednesday")
    )

    assert utc(asked["slots"][0]["start"]) == local(TUESDAY, 9)
    ids = reply_ids(asked)
    assert "waitlist:join" not in ids
    assert "waitlist:no" not in ids
    assert ids[-1] == "day:2026-03-10"
    (message,) = [m["text"] for m in asked["messages"]]
    assert "no appointment times then" in message
    assert "waitlist" not in message
    assert message.endswith(":")

    again = await chat.say("I'll wait", understood(intent="other", reply_choice="join_waitlist"))

    assert "did not understand" in text_of(again)
    assert await _rows(desk, "SELECT * FROM waitlist_entries WHERE company_id = :c") == []


async def test_T_P8_06_a_closed_day_in_romanian(chat: Chat) -> None:
    await chat.start(language="ro")
    asked = await chat.say(
        "cardio sâmbătă", understood(service_text="cardio", date_phrase="sâmbătă")
    )
    assert "Nu avem ore de programare atunci" in text_of(asked)
    assert "așteptare" not in text_of(asked)


async def test_T_P8_06_a_typed_time_outside_the_hours_offers_no_waitlist(
    chat: Chat, desk: Desk
) -> None:
    await _book_out(desk, TUESDAY)
    await chat.start(language="en")
    asked = await chat.say(
        "cardio tomorrow at 14:00",
        understood(service_text="cardio", date_phrase="tomorrow", time="14:00"),
    )

    assert asked["slots"]
    assert "waitlist:join" not in reply_ids(asked)
    assert "no appointment times then" in text_of(asked)


async def test_T_P8_06_a_typed_time_that_is_taken_offers_the_waitlist(
    chat: Chat, desk: Desk
) -> None:
    await desk.booked(local(TUESDAY, 10))
    await chat.start(language="en")
    asked = await chat.say(
        "cardio tomorrow at 10:00",
        understood(service_text="cardio", date_phrase="tomorrow", time="10:00"),
    )

    assert "nothing free then" in text_of(asked)
    assert reply_ids(asked)[-2:] == ["waitlist:join", "waitlist:no"]


async def test_T_P8_06_no_schedule_at_all_offers_no_waitlist(chat: Chat, desk: Desk) -> None:
    await desk.conn.execute(
        text("DELETE FROM schedule_blocks WHERE company_id = :c"), {"c": desk.tenant.company_id}
    )
    await chat.start(language="en")
    asked = await chat.say("cardio", understood(service_text="cardio"))

    assert asked["slots"] == []
    assert reply_ids(asked) == []
    assert "no free times" in text_of(asked)
    assert "waitlist" not in text_of(asked)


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
    assert reply_ids(sorry)[-1] == "day:2026-03-17"  # the day after the last one listed (10th)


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


async def test_T_P8_04_understand_message_sees_service_names_and_open_field_keys(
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
    await chat.start(language="en")
    await chat.say("Vreau consultatie", understood(service_text="consultatie"))
    (prompt,) = [p for p in chat.models.prompts() if p.schema.__name__ == "Understanding"]
    assert f"The company's services: {CARDIO}." in prompt.system
    assert "reason" in prompt.system
    assert "cnp" not in prompt.system  # sensitive keys are asked directly (T-P8-14)


async def test_T_P8_05_unknown_service_is_not_understood(chat: Chat) -> None:
    await chat.start(language="en")
    asked = await chat.say("pizza", understood(service_text="pizza"))
    assert "did not understand" in text_of(asked)
    other = await chat.say("hmm", understood(intent="other"))
    assert "did not understand" in text_of(other)


async def test_T_P8_05_unrecognised_answer_repeats_the_pending_question(
    chat: Chat, desk: Desk
) -> None:
    await _book_out(desk, TUESDAY)
    await chat.start(language="en")
    asked = await chat.say(
        "cardio tomorrow", understood(service_text="cardio", date_phrase="tomorrow")
    )
    assert "waitlist:join" in reply_ids(asked)

    again = await chat.say("O sa astept", understood(intent="other"))

    texts = [m["text"] for m in again["messages"]]
    assert "did not understand" in texts[0]
    assert "Which service" not in text_of(again)
    assert texts[1:] == [m["text"] for m in asked["messages"]]
    assert again["quick_replies"] == asked["quick_replies"]
    assert again["slots"] == asked["slots"]
    picked = await chat.pick(again["slots"][0]["quick_reply_id"])  # the options still work
    assert picked["summary"] is not None
    # Asked a second time, the apology is not repeated twice.
    third = await chat.say("hmm", understood(intent="other"))
    assert sum("did not understand" in m["text"] for m in third["messages"]) == 1
    assert third["summary"] == picked["summary"]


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


# --- T-P8-09: A5 handoff ----------------------------------------------------------------------


async def _inbox(desk: Desk) -> list[Any]:
    return await _rows(desk, "SELECT * FROM inbox_items WHERE company_id = :c ORDER BY created_at")


async def test_T_P8_09_three_unrecognised_turns_hand_off(chat: Chat, desk: Desk) -> None:
    await desk.conn.execute(
        text("UPDATE companies SET inbox_email = 'desk@example.eu' WHERE id = :c"),
        {"c": desk.tenant.company_id},
    )
    await chat.start(language="en")
    found = await chat.say("cardio", understood(service_text="cardio"))
    await chat.pick(found["slots"][0]["quick_reply_id"])
    for word in ("blah", "pizza"):
        turn = await chat.say(word, understood(intent="other"))
        assert turn["session"]["status"] == "open"
    chat.models.for_node_model("handoff_summary").script(
        {"summary": "Client wanted cardiology, then wrote things not understood."}
    )

    handed = await chat.say("qwerty", understood(intent="other"))

    assert handed["session"]["status"] == "handed_off"
    assert "staff" in text_of(handed).lower()
    assert handed["quick_replies"] == []
    (item,) = await _inbox(desk)
    assert item.kind == "not_understood"
    assert item.summary == "Client wanted cardiology, then wrote things not understood."
    assert str(item.session_id) == chat.session_id
    assert item.client_id is not None
    (hold,) = await _appointments(desk)
    assert hold.status == "expired"
    prompt = chat.models.nodes["handoff_summary"].calls[0]
    assert "qwerty" in prompt.user
    assert "cardio" in prompt.user
    alerts = await _rows(desk, "SELECT * FROM notifications WHERE template_key = 'staff_alert'")
    assert len(alerts) == 1
    assert (await chat.send(expect=409, text="hello"))["code"] == "session_closed"


async def test_T_P8_09_failed_escalation_hands_off_at_once(chat: Chat, desk: Desk) -> None:
    await chat.start(language="en")
    chat.models.for_node_model("understand_message").script({"intent": "x"}, {"intent": "y"})
    chat.models.escalation.script({"intent": "z"})
    chat.models.unavailable.add("handoff_summary")

    handed = await chat.send(text="I want to complain about my bill")

    assert handed["session"]["status"] == "handed_off"
    (item,) = await _inbox(desk)
    assert item.kind == "handoff"
    assert item.summary  # a fixed summary when the model is unavailable
    assert "complain" not in item.summary


# --- T-P8-15: turn limit ----------------------------------------------------------------------


async def test_T_P8_15_turn_limit_hands_off(chat: Chat, desk: Desk) -> None:
    await desk.conn.execute(
        text("UPDATE companies SET max_turns_per_session = 3 WHERE id = :c"),
        {"c": desk.tenant.company_id},
    )
    await chat.start(language="en")
    found = await chat.say("cardio", understood(service_text="cardio"))
    second = await chat.pick(found["slots"][0]["quick_reply_id"])
    assert second["session"]["turns"] == 2
    assert second["session"]["status"] == "open"

    handed = await chat.pick("confirm")  # the third turn reaches the limit

    assert handed["session"]["status"] == "handed_off"
    assert handed["session"]["turns"] == 3
    assert handed["appointment"] is None
    (item,) = await _inbox(desk)
    assert item.kind == "handoff"
    assert "turn limit" in item.summary
    (hold,) = await _appointments(desk)
    assert hold.status == "expired"


# --- T-P8-10: A6 idle timeout -----------------------------------------------------------------


async def _session_row(desk: Desk, session_id: str) -> Any:
    (row,) = await _rows(desk, "SELECT * FROM sessions WHERE id = :s", s=session_id)
    return row


async def test_T_P8_10_idle_session_expires_and_releases_its_hold(
    chat: Chat, desk: Desk, clock: Any, worker: Any
) -> None:
    await desk.set_service(hold_minutes=60)
    await chat.start(language="en")
    found = await chat.say("cardio", understood(service_text="cardio"))
    await chat.pick(found["slots"][0]["quick_reply_id"])
    busy = Chat(chat.api, desk, chat.models, chat.key)
    await busy.start(language="en", client={"phone": "+40721999888"})

    clock.advance(timedelta(minutes=14, seconds=59))
    assert (await worker.run_once())["sessions"] == 0
    await busy.say("hello", understood(intent="book"))  # keeps the second session alive
    clock.advance(timedelta(seconds=1))
    assert (await worker.run_once())["sessions"] == 1

    idle = await _session_row(desk, chat.session_id)
    assert (idle.status, idle.ended_at) == ("expired", clock.now())
    (hold,) = await _appointments(desk)
    assert hold.status == "expired"
    assert (await _session_row(desk, busy.session_id)).status == "open"
    assert (await chat.send(expect=409, text="hello"))["code"] == "session_closed"


async def test_T_P8_10_a_late_message_finds_the_session_expired(
    chat: Chat, desk: Desk, clock: Any
) -> None:
    await desk.set_service(hold_minutes=60)
    await chat.start(language="en")
    found = await chat.say("cardio", understood(service_text="cardio"))
    await chat.pick(found["slots"][0]["quick_reply_id"])
    clock.advance(timedelta(minutes=15))

    late = await chat.send(expect=409, text="yes")

    assert late["code"] == "session_closed"
    assert (await _session_row(desk, chat.session_id)).status == "expired"
    (hold,) = await _appointments(desk)
    assert hold.status == "expired"


# --- T-P8-11: A7 existing appointment ---------------------------------------------------------

NEXT_TUESDAY = TUESDAY + timedelta(days=7)


async def _existing(chat: Chat, desk: Desk, messaging: Any) -> tuple[uuid.UUID, str]:
    """A booked appointment next Tuesday 10:00 and a client token for its client."""
    client_id = await factories.create_client(
        desk.conn, desk.tenant.company_id, phone_e164=PHONE, name="Ana Pop"
    )
    await desk.conn.execute(
        text(
            "INSERT INTO client_consents (company_id, client_id, channel, granted, source, "
            "recorded_at) VALUES (:c, :client, 'sms', true, 'api', now())"
        ),
        {"c": desk.tenant.company_id, "client": client_id},
    )
    appointment_id = await desk.booked(local(NEXT_TUESDAY, 10), client_id)
    return appointment_id, await client_token(chat.api, desk, messaging)


async def test_T_P8_11_existing_appointment_shown_with_choices(
    chat: Chat, desk: Desk, messaging: Any
) -> None:
    appointment_id, token = await _existing(chat, desk, messaging)
    await chat.start(language="en", client_token=token)
    shown = await chat.say("cardio", understood(service_text="cardio"))
    (existing,) = await _rows(desk, "SELECT * FROM appointments WHERE id = :a", a=appointment_id)
    assert existing.reference_code in text_of(shown)
    assert "2026-03-10 10:00" in text_of(shown)
    assert reply_ids(shown) == ["existing:keep", "existing:reschedule", "existing:another"]

    kept = await chat.pick("existing:keep")
    assert kept["session"]["status"] == "closed"
    (still,) = await _rows(desk, "SELECT status FROM appointments WHERE id = :a", a=appointment_id)
    assert still.status == "booked"


async def test_T_P8_11_reschedule_from_the_conversation(
    chat: Chat, desk: Desk, messaging: Any
) -> None:
    appointment_id, token = await _existing(chat, desk, messaging)
    await desk.resource("Dr. Ionescu")
    await chat.start(language="en", client_token=token)
    await chat.say("cardio", understood(service_text="cardio"))
    slots = await chat.pick("existing:reschedule")
    assert {s["resource_id"] for s in slots["slots"]} == {str(desk.resource_id)}  # same resource
    summary = await chat.pick(slots["slots"][0]["quick_reply_id"])
    assert utc(summary["summary"]["start"]) == local(TUESDAY, 9)

    done = await chat.pick("confirm")

    new = done["appointment"]
    assert new["status"] == "booked"
    assert new["reference_code"] in text_of(done)
    assert done["session"]["status"] == "closed"
    (old,) = await _rows(desk, "SELECT * FROM appointments WHERE id = :a", a=appointment_id)
    assert (old.status, old.cancel_reason) == ("cancelled", "rescheduled")
    (moved,) = await _rows(desk, "SELECT * FROM appointments WHERE id = :a", a=new["id"])
    assert moved.rescheduled_from_id == appointment_id


async def test_T_P8_11_book_another_continues(chat: Chat, desk: Desk, messaging: Any) -> None:
    _, token = await _existing(chat, desk, messaging)
    await chat.start(language="en", client_token=token)
    await chat.say("cardio", understood(service_text="cardio"))
    another = await chat.pick("existing:another")
    assert another["slots"]
    summary = await chat.pick(another["slots"][0]["quick_reply_id"])
    done = await chat.pick("confirm")
    assert summary["summary"] is not None
    assert done["appointment"]["status"] == "booked"


async def test_T_P8_11_reschedule_past_the_cutoff_is_refused(
    chat: Chat, desk: Desk, messaging: Any
) -> None:
    await desk.set_service(cancellation_cutoff_minutes=60 * 24 * 10)
    appointment_id, token = await _existing(chat, desk, messaging)
    await chat.start(language="en", client_token=token)
    await chat.say("cardio", understood(service_text="cardio"))
    refused = await chat.pick("existing:reschedule")
    assert "too late" in text_of(refused).lower()
    (item,) = await _inbox(desk)
    assert (item.kind, item.appointment_id) == ("past_cutoff", appointment_id)


async def test_T_P8_11_unverified_client_is_not_shown_the_appointment(
    chat: Chat, desk: Desk, messaging: Any
) -> None:
    await _existing(chat, desk, messaging)
    await chat.start(language="en")
    found = await chat.say("cardio", understood(service_text="cardio"))
    assert "existing:keep" not in reply_ids(found)
    assert found["slots"]


async def test_T_P8_11_a_token_of_another_client_is_refused(
    chat: Chat, desk: Desk, messaging: Any
) -> None:
    _, token = await _existing(chat, desk, messaging)
    problem = await chat.start(
        expect=401, client_token=token, client={"phone": "+40721999888"}, language="en"
    )
    assert problem["code"] == "unauthorized"


# --- T-P8-14: no codes or sensitive values reach a model -------------------------------------

CNP = "1900101123456"


async def test_T_P8_14_model_inputs_never_contain_codes_or_sensitive_values(
    chat: Chat, desk: Desk
) -> None:
    fields = '[{"key": "cnp", "label": "Personal ID", "type": "text", "sensitive": true}]'
    await desk.conn.execute(
        text("UPDATE services SET required_fields = CAST(:f AS jsonb) WHERE id = :s"),
        {"f": fields, "s": desk.service_id},
    )
    await _faq(desk, "Is there parking?", "Free parking behind the clinic.")
    await chat.start(language="en")
    await chat.pick(f"service:{desk.service_id}")
    found = await chat.send(text=CNP)  # the field answer itself never reaches a model
    assert found["slots"]
    chat.models.for_node_model("answer_question").script({"faq_number": 1})
    await chat.say(
        f"my ID is {CNP} and the code was 482913, is there parking?",
        understood(intent="question"),
    )
    for word in ("blah", "pizza", f"again {CNP} 482913"):
        await chat.say(word, understood(intent="other"))

    prompts = chat.models.prompts()
    assert {p.schema.__name__ for p in prompts} >= {"Understanding", "FaqPick", "HandoffSummary"}
    for prompt in prompts:
        for secret in (CNP, "482913"):
            assert secret not in prompt.system
            assert secret not in prompt.user


# --- T-P8-05: the client types the day and the time instead of picking a slot ---------------

NEXT_TUESDAY = TUESDAY + timedelta(days=7)


async def test_T_P8_05_typed_day_and_time_after_choosing_a_resource_holds_that_slot(
    chat: Chat, desk: Desk
) -> None:
    await desk.resource("Dr. Ionescu")
    await chat.start(language="en")
    await chat.say("cardio", understood(service_text="cardio"))
    listed = await chat.pick(f"resource:{desk.resource_id}")
    assert listed["slots"]

    summary = await chat.say("10.03 at 10:30", understood(date_phrase="10.03 at 10:30"))
    assert summary["summary"] is not None, text_of(summary)
    assert utc(summary["summary"]["start"]) == local(NEXT_TUESDAY, 10, 30)
    assert summary["summary"]["resource"] == "Dr. Popescu"
    assert reply_ids(summary) == ["confirm", "change"]
    (hold,) = await _appointments(desk)
    assert (hold.status, hold.resource_id) == ("held", desk.resource_id)
    done = await chat.pick("confirm")
    assert done["appointment"]["status"] == "booked"


async def test_T_P8_05_typed_time_from_the_model_with_a_named_resource(
    chat: Chat, desk: Desk
) -> None:
    await desk.resource("Dr. Ionescu")
    await chat.start(language="en")
    summary = await chat.say(
        "cardio with Popescu on 10/03 at 11:00",
        understood(
            service_text="cardio", resource_text="Popescu", date_phrase="10/03", time="11:00"
        ),
    )
    assert summary["summary"] is not None, text_of(summary)
    assert utc(summary["summary"]["start"]) == local(NEXT_TUESDAY, 11)


async def test_T_P8_05_typed_time_that_is_taken_shows_the_nearest_times(
    chat: Chat, desk: Desk
) -> None:
    await desk.booked(local(TUESDAY, 10, 30))
    await chat.start(language="en")
    await chat.say("cardio", understood(service_text="cardio"))
    asked = await chat.say("tuesday 10:30", understood(date_phrase="tuesday 10:30"))
    assert asked["summary"] is None
    starts = [utc(s["start"]) for s in asked["slots"]]
    assert local(TUESDAY, 10, 30) not in starts
    assert {local(TUESDAY, 10), local(TUESDAY, 11)} <= set(starts)
    assert [a.status for a in await _appointments(desk)] == ["booked"]  # nothing held


async def test_T_P8_05_typed_time_alone_while_times_are_offered_is_understood(
    chat: Chat, desk: Desk
) -> None:
    await desk.booked(local(TUESDAY, 10, 30))
    await desk.booked(local(TUESDAY, 11, 30))
    await chat.start(language="en")
    await chat.say("cardio", understood(service_text="cardio"))
    await chat.say("tuesday 10:30", understood(date_phrase="tuesday 10:30"))

    asked = await chat.say("la ora 11:30", understood(intent="other", time="11:30"))

    assert "did not understand" not in text_of(asked)
    assert "nothing free then" in text_of(asked)
    starts = [utc(s["start"]) for s in asked["slots"]]
    assert local(TUESDAY, 11, 30) not in starts
    assert {local(TUESDAY, 10), local(TUESDAY, 11)} <= set(starts)


async def test_T_P8_05_typed_time_alone_is_on_the_day_of_the_listed_times(
    chat: Chat, desk: Desk
) -> None:
    await chat.start(language="en")
    asked = await chat.say(
        "cardio on Wednesday", understood(service_text="cardio", date_phrase="Wednesday")
    )
    assert {utc(s["start"]) for s in asked["slots"]} >= {local(TUESDAY, 10, 30)}

    summary = await chat.say("la ora 10:30", understood(intent="other", time="10:30"))

    assert summary["summary"] is not None, text_of(summary)
    assert utc(summary["summary"]["start"]) == local(TUESDAY, 10, 30)


async def test_T_P8_05_typed_time_alone_is_on_the_first_listed_day_that_has_it(
    chat: Chat, desk: Desk
) -> None:
    await desk.booked(local(TUESDAY, 9))
    await desk.booked(local(TUESDAY, 10, 30))
    await chat.start(language="en")
    await chat.say("cardio", understood(service_text="cardio"))
    asked = await chat.say("tuesday 10:30", understood(date_phrase="tuesday 10:30"))
    assert local(NEXT_TUESDAY, 9) in {utc(s["start"]) for s in asked["slots"]}

    summary = await chat.say("9:00", understood(intent="other", time="09:00"))

    assert summary["summary"] is not None, text_of(summary)
    assert utc(summary["summary"]["start"]) == local(NEXT_TUESDAY, 9)


async def test_T_P8_05_change_after_a_typed_time_lists_the_slots_again(
    chat: Chat, desk: Desk
) -> None:
    await chat.start(language="en")
    await chat.say("cardio", understood(service_text="cardio"))
    await chat.say("3/3 9:30", understood(date_phrase="3/3 9:30"))
    again = await chat.pick("change")
    assert again["summary"] is None
    assert utc(again["slots"][0]["start"]) == local(TUESDAY, 9)


async def test_T_P8_05_day_first_numeric_date_finds_that_day(chat: Chat, desk: Desk) -> None:
    await chat.start(language="en")
    found = await chat.say("cardio 10/03", understood(service_text="cardio", date_phrase="10/03"))
    assert "waitlist:join" not in reply_ids(found)
    assert utc(found["slots"][0]["start"]) == local(NEXT_TUESDAY, 9)
