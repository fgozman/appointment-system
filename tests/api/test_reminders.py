"""Reminders and replies (BR-09, Flow B): T-P5-05 at booking, T-P5-08 confirm replies,
T-P5-09 cancel and reschedule replies.

The API clock is Monday 2 March 2026 11:00 local; the appointment is Tuesday 09:30 local.
Default offsets [1440, 120]: 1440 is already past; 120 (07:30) falls in quiet hours and
moves to 08:00.
"""

import uuid
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from appointments.db.tenancy import Actor
from appointments.services import reminder_replies
from appointments.services.reminder_replies import InboundReply
from appointments.worker.runner import Worker
from tests.api.booking import PHONE, TUESDAY, Desk, commit, desk, held, local
from tests.api.database import SharedConnectionDatabase
from tests.fakes.chat_model import FakeChatModelFactory
from tests.fakes.clock import FakeClock
from tests.fakes.messaging import FakeMessaging
from tests.fakes.waitlist import RecordingWaitlist
from tests.integration import factories

__all__ = ["desk"]
START = local(TUESDAY, 9, 30)
MONDAY = TUESDAY - timedelta(days=1)


async def book(api: httpx.AsyncClient, desk: Desk, **values: Any) -> dict[str, Any]:
    hold_id = await held(api, desk, values.pop("start", START))
    response = await commit(api, desk, hold_id, consents=["whatsapp", "sms"], **values)
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def reminders(desk: Desk, appointment_id: str) -> list[tuple[int, Any, str]]:
    rows = await desk.conn.execute(
        text(
            "SELECT offset_minutes, send_at, status FROM reminders WHERE appointment_id = :a "
            "ORDER BY offset_minutes DESC"
        ),
        {"a": appointment_id},
    )
    return [tuple(r) for r in rows]


# --- T-P5-05 -------------------------------------------------------------------------------


async def test_T_P5_05_booking_creates_one_reminder_per_offset_past_skipped(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    await desk.set_service(reminder_offsets_minutes=[1500, 1440, 240])
    booked = await book(api, desk, start=local(TUESDAY, 11, 30))
    # 1500 → Monday 10:30, already past at booking; 1440 → Monday 11:30; 240 → 07:30 → 08:00
    assert await reminders(desk, booked["id"]) == [
        (1440, local(MONDAY, 11, 30), "pending"),
        (240, local(TUESDAY, 8), "pending"),
    ]


async def test_T_P5_05_company_default_offsets_and_quiet_hours_at_booking(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    booked = await book(api, desk)
    assert await reminders(desk, booked["id"]) == [(120, local(TUESDAY, 8), "pending")]


async def test_T_P5_05_reschedule_schedules_the_new_appointment(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    booked = await book(api, desk)
    new_hold = await held(api, desk, local(TUESDAY, 11))
    response = await api.post(
        f"/v1/appointments/{booked['id']}/reschedule",
        json={"hold_id": new_hold},
        headers=desk.tenant.headers(),
    )
    assert response.status_code == 200, response.text
    assert await reminders(desk, booked["id"]) == [(120, local(TUESDAY, 8), "cancelled")]
    assert await reminders(desk, new_hold) == [(120, local(TUESDAY, 9), "pending")]


async def test_T_P5_05_due_reminder_is_sent_by_the_worker(
    api: httpx.AsyncClient,
    desk: Desk,
    worker: Worker,
    messaging: FakeMessaging,
    clock: FakeClock,
) -> None:
    booked = await book(api, desk)
    await worker.run_once()  # sends the booking confirmation only
    assert [m.template for m in messaging.sent] == ["booking_confirmed"]

    clock.set(local(TUESDAY, 8))
    await worker.run_once()

    assert [m.template for m in messaging.sent] == ["booking_confirmed", "reminder"]
    reminder = messaging.sent[1]
    assert reminder.to == PHONE
    assert reminder.variables["reference_code"] == booked["reference_code"]
    assert (await reminders(desk, booked["id"]))[0][2] == "sent"


# --- T-P5-08 / T-P5-09 ---------------------------------------------------------------------


async def reply(
    database: SharedConnectionDatabase,
    desk: Desk,
    booked: dict[str, Any],
    clock: FakeClock,
    waitlist: RecordingWaitlist,
    chat_models: FakeChatModelFactory,
    text_: str | None = None,
    button: str | None = None,
    channel: str = "whatsapp",
) -> reminder_replies.ReplyOutcome:
    actor = Actor("client", booked["client_id"], channel)  # type: ignore[arg-type]
    async with database.tenant(desk.tenant.company_id, actor) as conn:
        return await reminder_replies.handle_reply(
            conn,
            uuid.UUID(booked["id"]),
            InboundReply(channel, PHONE, text_, button),
            clock.now(),
            reminder_replies.ReplyDeps(desk_notices(), waitlist, chat_models),
        )


def desk_notices() -> Any:
    from appointments.services.notices import Notices
    from tests.api.conftest import PUBLIC_BASE_URL

    return Notices(PUBLIC_BASE_URL)


@pytest.fixture
async def reminded(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, clock: FakeClock
) -> dict[str, Any]:
    """Booked; the 08:00 reminder has gone out; it is now 08:05."""
    booked = await book(api, desk)
    clock.set(local(TUESDAY, 8, 5))
    await worker.run_once()
    return booked


@pytest.mark.parametrize(
    ("text_", "button", "channel"),
    [
        (None, "confirm:{ref}", "whatsapp"),
        ("1", None, "sms"),
        (" 1 ", None, "whatsapp"),
    ],
)
async def test_T_P5_08_confirm_by_button_or_keyword(
    database: SharedConnectionDatabase,
    desk: Desk,
    reminded: dict[str, Any],
    clock: FakeClock,
    waitlist: RecordingWaitlist,
    chat_models: FakeChatModelFactory,
    worker: Worker,
    messaging: FakeMessaging,
    text_: str | None,
    button: str | None,
    channel: str,
) -> None:
    button = button and button.format(ref=reminded["reference_code"])
    outcome = await reply(
        database, desk, reminded, clock, waitlist, chat_models, text_, button, channel
    )
    assert (outcome.choice, outcome.result) == ("confirm", "confirmed")
    assert chat_models.calls == []  # buttons and keywords never reach a model
    row = await desk.row(reminded["id"])
    assert (row.status, row.confirmed_at) == ("confirmed", clock.now())
    events = await desk.conn.execute(
        text(
            "SELECT actor_type, actor_id, channel FROM appointment_events "
            "WHERE appointment_id = :a AND to_status = 'confirmed'"
        ),
        {"a": reminded["id"]},
    )
    assert [tuple(e) for e in events] == [("client", reminded["client_id"], channel)]
    await worker.run_once()
    thanks = messaging.sent[-1]
    assert (thanks.channel, thanks.to) == (channel, PHONE)
    assert (thanks.template or "confirmation_received") == "confirmation_received"
    if channel == "sms":
        assert reminded["reference_code"] in thanks.text


async def test_T_P5_08_confirm_by_free_text_uses_classify_reply(
    database: SharedConnectionDatabase,
    desk: Desk,
    reminded: dict[str, Any],
    clock: FakeClock,
    waitlist: RecordingWaitlist,
    chat_models: FakeChatModelFactory,
) -> None:
    chat_models.model.script({"reply_choice": "confirm", "confidence": 0.93})
    outcome = await reply(
        database, desk, reminded, clock, waitlist, chat_models, "Da, vin sigur mâine"
    )
    assert (outcome.choice, outcome.result) == ("confirm", "confirmed")
    [(node, company_id)] = chat_models.calls
    assert (node, company_id) == ("classify_reply", desk.tenant.company_id)
    prompt = chat_models.model.calls[0]
    assert "Da, vin sigur mâine" in prompt.user
    assert PHONE not in prompt.system + prompt.user
    assert (await desk.row(reminded["id"])).status == "confirmed"


async def test_T_P5_08_confirm_skips_the_remaining_reminders(
    api: httpx.AsyncClient,
    database: SharedConnectionDatabase,
    desk: Desk,
    clock: FakeClock,
    waitlist: RecordingWaitlist,
    chat_models: FakeChatModelFactory,
) -> None:
    await desk.set_service(reminder_offsets_minutes=[1200, 60])
    booked = await book(api, desk, start=local(TUESDAY, 11, 30))
    await reply(database, desk, booked, clock, waitlist, chat_models, "1", channel="sms")
    assert [r[2] for r in await reminders(desk, booked["id"])] == ["skipped", "skipped"]


async def test_T_P5_08_reply_from_another_number_is_ignored(
    database: SharedConnectionDatabase,
    desk: Desk,
    reminded: dict[str, Any],
    clock: FakeClock,
    chat_models: FakeChatModelFactory,
    waitlist: RecordingWaitlist,
) -> None:
    actor = Actor("client", reminded["client_id"], "sms")
    async with database.tenant(desk.tenant.company_id, actor) as conn:
        outcome = await reminder_replies.handle_reply(
            conn,
            uuid.UUID(reminded["id"]),
            InboundReply("sms", "+40799999999", "1", None),
            clock.now(),
            reminder_replies.ReplyDeps(desk_notices(), waitlist, chat_models),
        )
    assert outcome.result == "not_verified"
    assert (await desk.row(reminded["id"])).status == "booked"


async def test_T_P5_09_cancel_reply_runs_flow_c_cancel(
    database: SharedConnectionDatabase,
    desk: Desk,
    reminded: dict[str, Any],
    clock: FakeClock,
    waitlist: RecordingWaitlist,
    chat_models: FakeChatModelFactory,
    worker: Worker,
    messaging: FakeMessaging,
) -> None:
    await desk.set_service(cancellation_cutoff_minutes=60)
    outcome = await reply(database, desk, reminded, clock, waitlist, chat_models, "2", None, "sms")
    assert (outcome.choice, outcome.result) == ("cancel", "cancelled")
    row = await desk.row(reminded["id"])
    assert (row.status, row.cancel_reason) == ("cancelled", "client_request")
    assert [str(a["id"]) for a in waitlist.freed] == [reminded["id"]]
    await worker.run_once()
    last = messaging.sent[-1]
    assert (last.channel, last.to) == ("sms", PHONE)
    assert reminded["reference_code"] in last.text
    assert "cancelled" in last.text


async def test_T_P5_09_cancel_reply_after_cutoff_tells_client_and_staff(
    database: SharedConnectionDatabase,
    desk: Desk,
    reminded: dict[str, Any],
    clock: FakeClock,
    waitlist: RecordingWaitlist,
    chat_models: FakeChatModelFactory,
    worker: Worker,
    messaging: FakeMessaging,
) -> None:
    # 08:05 is after the default 120-minute cutoff for 09:30
    outcome = await reply(database, desk, reminded, clock, waitlist, chat_models, "2", None, "sms")
    assert (outcome.choice, outcome.result) == ("cancel", "past_cutoff")
    assert (await desk.row(reminded["id"])).status == "booked"
    # (the 07:30 confirmation deadline has also flagged it `unconfirmed`, T-P5-13)
    kinds = await desk.conn.scalars(
        text("SELECT kind FROM inbox_items WHERE kind <> 'unconfirmed'")
    )
    assert list(kinds) == ["past_cutoff"]
    await worker.run_once()
    assert "too late" in messaging.sent[-1].text


async def test_T_P5_09_reschedule_reply_sends_the_reschedule_link(
    database: SharedConnectionDatabase,
    desk: Desk,
    reminded: dict[str, Any],
    clock: FakeClock,
    waitlist: RecordingWaitlist,
    chat_models: FakeChatModelFactory,
    worker: Worker,
    messaging: FakeMessaging,
) -> None:
    outcome = await reply(
        database,
        desk,
        reminded,
        clock,
        waitlist,
        chat_models,
        None,
        f"reschedule:{reminded['reference_code']}",
    )
    assert (outcome.choice, outcome.result) == ("reschedule", "reschedule_offered")
    assert (await desk.row(reminded["id"])).status == "booked"
    await worker.run_once()
    last = messaging.sent[-1]
    assert (last.channel, last.template) == ("whatsapp", "reschedule_requested")
    link = f"https://api.example.eu/v1/appointments/by-reference/{reminded['reference_code']}"
    assert last.variables["reschedule_link"] == link


async def test_T_P5_08_unclear_and_inapplicable_replies_change_nothing(
    database: SharedConnectionDatabase,
    desk: Desk,
    reminded: dict[str, Any],
    clock: FakeClock,
    waitlist: RecordingWaitlist,
    chat_models: FakeChatModelFactory,
) -> None:
    chat_models.model.script({"reply_choice": None, "confidence": 0.4})
    unclear = await reply(database, desk, reminded, clock, waitlist, chat_models, "poate")
    assert (unclear.choice, unclear.result) == (None, "unclear")
    assert (await reply(database, desk, reminded, clock, waitlist, chat_models, "")).result == (
        "unclear"
    )
    # confirming twice thanks again; once cancelled, replies no longer apply
    assert (await reply(database, desk, reminded, clock, waitlist, chat_models, "1")).result == (
        "confirmed"
    )
    assert (await reply(database, desk, reminded, clock, waitlist, chat_models, "1")).result == (
        "confirmed"
    )
    await desk.conn.execute(
        text(
            "UPDATE appointments SET status = 'cancelled', cancel_reason = 'staff_request' "
            "WHERE id = :a"
        ),
        {"a": reminded["id"]},
    )
    for keyword in ("1", "2"):
        outcome = await reply(database, desk, reminded, clock, waitlist, chat_models, keyword)
        assert outcome.result == "not_applicable"


async def test_T_P5_05_reminders_skipped_or_failed_when_not_sendable(
    api: httpx.AsyncClient,
    desk: Desk,
    worker: Worker,
    clock: FakeClock,
    messaging: FakeMessaging,
) -> None:
    cancelled = await book(api, desk)
    await desk.conn.execute(
        text(
            "UPDATE appointments SET status = 'cancelled', cancel_reason = 'staff_request' "
            "WHERE id = :a"
        ),
        {"a": cancelled["id"]},
    )
    hold_id = await held(api, desk, local(TUESDAY, 10, 30), client={"phone": "+40722222222"})
    no_consent = (await commit(api, desk, hold_id)).json()
    await desk.conn.execute(text("UPDATE reminders SET status = 'pending'"))
    clock.set(local(TUESDAY, 9))
    await worker.run_once()
    assert (await reminders(desk, cancelled["id"]))[0][2] == "skipped"
    assert (await reminders(desk, no_consent["id"]))[0][2] == "failed"
    assert [m.template for m in messaging.sent] == ["booking_confirmed"]


async def test_T_P5_01_location_comes_from_the_resource_or_its_schedule_block(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, messaging: FakeMessaging
) -> None:
    company = desk.tenant.company_id
    cabinet = await factories.create_location(desk.conn, company)
    await desk.conn.execute(
        text("UPDATE locations SET address = 'Str. Mare 1' WHERE id = :l"), {"l": cabinet}
    )
    await desk.conn.execute(
        text("UPDATE schedule_blocks SET location_id = :l WHERE resource_id = :r"),
        {"l": cabinet, "r": desk.resource_id},
    )
    await book(api, desk)
    await worker.run_once()
    assert messaging.sent[-1].variables["location"] == "Cabinet 1, Str. Mare 1"
