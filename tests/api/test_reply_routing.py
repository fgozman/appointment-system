"""Flow B 3 and 7: inbound replies matched to their reminder thread. T-P5-10 unclear twice
→ inbox `unclear_reply`; T-P5-11 replies after the start are not confirmations; T-P5-12
several upcoming appointments → the system asks which.

The clock starts Monday 2 March 2026 11:00 local; appointments are Tuesday 09:30 and 10:30
local, reminded at 08:00 and 08:30.
"""

from typing import Any

import httpx
import pytest
from sqlalchemy import text

from appointments.services import inbound
from appointments.services.inbound import InboundMessage, RouteDeps
from appointments.services.notices import Notices
from appointments.worker.runner import Worker
from tests.api.booking import PHONE, TUESDAY, Desk, commit, desk, held, local, make_desk
from tests.api.conftest import PUBLIC_BASE_URL, ApiTenant
from tests.api.database import SharedConnectionDatabase
from tests.fakes.chat_model import FakeChatModelFactory
from tests.fakes.clock import FakeClock
from tests.fakes.messaging import FakeMessaging
from tests.fakes.waitlist import RecordingWaitlist

__all__ = ["desk"]


async def book(api: httpx.AsyncClient, desk: Desk, hh: int, mm: int = 30) -> dict[str, Any]:
    hold_id = await held(api, desk, local(TUESDAY, hh, mm))
    response = await commit(api, desk, hold_id, consents=["whatsapp", "sms"])
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


@pytest.fixture
def route(
    database: SharedConnectionDatabase,
    clock: FakeClock,
    waitlist: RecordingWaitlist,
    chat_models: FakeChatModelFactory,
) -> Any:
    async def send(
        text_: str | None = None,
        button: str | None = None,
        channel: str = "whatsapp",
        phone: str = PHONE,
    ) -> inbound.RouteOutcome:
        message = InboundMessage(channel, phone, text_, button)  # type: ignore[arg-type]
        deps = RouteDeps(Notices(PUBLIC_BASE_URL), waitlist, chat_models)
        return await inbound.route_reply(database, message, clock.now(), deps)

    return send


async def remind(worker: Worker, clock: FakeClock, hh: int = 8, mm: int = 35) -> None:
    clock.set(local(TUESDAY, hh, mm))
    await worker.run_once()


async def statuses(desk: Desk) -> list[str]:
    rows = await desk.conn.scalars(
        text("SELECT status FROM appointments WHERE company_id = :c ORDER BY period"),
        {"c": desk.tenant.company_id},
    )
    return list(rows)


async def inbox_kinds(desk: Desk) -> list[str]:
    rows = await desk.conn.scalars(
        # `unconfirmed` items come from the deadline job (T-P5-13), not from replies
        text(
            "SELECT kind FROM inbox_items WHERE company_id = :c AND kind <> 'unconfirmed' "
            "ORDER BY created_at"
        ),
        {"c": desk.tenant.company_id},
    )
    return list(rows)


async def test_T_P5_10_unclear_twice_stays_booked_with_inbox_item(
    api: httpx.AsyncClient,
    desk: Desk,
    worker: Worker,
    clock: FakeClock,
    messaging: FakeMessaging,
    chat_models: FakeChatModelFactory,
    route: Any,
) -> None:
    booked = await book(api, desk, 9)
    await remind(worker, clock)
    chat_models.model.script(*[{"reply_choice": None, "confidence": 0.2}] * 3)

    first = await route("hmm, ce?")
    await worker.run_once()
    assert (first.result, str(first.appointment_id)) == ("unclear_repeated", booked["id"])
    assert [m.template for m in messaging.sent][-2:] == ["reminder", "reminder"]  # repeated once
    assert await inbox_kinds(desk) == []

    second = await route("nu stiu")
    assert second.result == "unclear_handed_off"
    assert await statuses(desk) == ["booked"]
    assert await inbox_kinds(desk) == ["unclear_reply"]

    third = await route("???")
    assert third.result == "unclear_handed_off"
    assert await inbox_kinds(desk) == ["unclear_reply"]  # one item per thread


async def test_T_P5_11_replies_after_the_start_are_not_confirmations(
    api: httpx.AsyncClient,
    desk: Desk,
    worker: Worker,
    clock: FakeClock,
    chat_models: FakeChatModelFactory,
    route: Any,
) -> None:
    booked = await book(api, desk, 9)
    await remind(worker, clock)
    clock.set(local(TUESDAY, 9, 30))  # exactly the start

    for reply in ("1", "da, confirm"):
        outcome = await route(reply)
        assert (outcome.result, str(outcome.appointment_id)) == ("after_start", booked["id"])
    button = await route(None, f"confirm:{booked['reference_code']}")
    assert button.result == "after_start"
    assert chat_models.calls == []
    assert await statuses(desk) == ["booked"]


async def test_T_P5_12_several_upcoming_appointments_ask_which(
    api: httpx.AsyncClient,
    desk: Desk,
    worker: Worker,
    clock: FakeClock,
    messaging: FakeMessaging,
    route: Any,
) -> None:
    first = await book(api, desk, 9)
    second = await book(api, desk, 10)
    await remind(worker, clock)
    assert [m.template for m in messaging.sent].count("reminder") == 2

    asked = await route("1", channel="sms")
    assert (asked.result, asked.appointment_id) == ("which_asked", None)
    await worker.run_once()
    question = messaging.sent[-1]
    assert (question.channel, question.to) == ("sms", PHONE)
    assert first["reference_code"] in question.text
    assert second["reference_code"] in question.text
    assert await statuses(desk) == ["booked", "booked"]

    answer = await route(f"1 {second['reference_code'].lower()}", channel="sms")
    assert (answer.result, str(answer.appointment_id)) == ("confirmed", second["id"])
    assert await statuses(desk) == ["booked", "confirmed"]


async def test_T_P5_12_a_button_names_its_appointment(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, clock: FakeClock, route: Any
) -> None:
    first = await book(api, desk, 9)
    await book(api, desk, 10)
    await remind(worker, clock)
    outcome = await route(None, f"confirm:{first['reference_code']}")
    assert (outcome.result, str(outcome.appointment_id)) == ("confirmed", first["id"])
    assert await statuses(desk) == ["confirmed", "booked"]


async def test_T_P5_12_unknown_numbers_and_references_match_nothing(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, clock: FakeClock, route: Any
) -> None:
    await book(api, desk, 9)
    assert (await route("1")).result == "no_thread"  # no reminder sent yet
    await remind(worker, clock)
    assert (await route("1", phone="+40799999999")).result == "no_thread"
    assert (await route("1 APT-ZZZZZZ")).result == "which_asked"


async def test_T_P5_12_the_latest_reminder_decides_the_company(
    api: httpx.AsyncClient,
    desk: Desk,
    tenant_b: ApiTenant,
    worker: Worker,
    clock: FakeClock,
    route: Any,
) -> None:
    other = await make_desk(tenant_b)
    theirs = await book(api, other, 9)
    await remind(worker, clock, 8, 1)  # company B's reminder goes out first
    ours = await book(api, desk, 10)
    await remind(worker, clock, 8, 35)
    outcome = await route("1")
    assert (outcome.result, str(outcome.appointment_id)) == ("confirmed", ours["id"])
    assert theirs["id"] != ours["id"]
    assert await statuses(other) == ["booked"]
