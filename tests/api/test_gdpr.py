"""T-P9-04: GDPR export returns all data held about a client; erasure removes or anonymises
it, runs at once and is idempotent (SPEC 14, 10.2 Admin; user token only, BR-23)."""

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from appointments.services import inbox
from tests.api.booking import TUESDAY, Desk, commit, desk, held, local
from tests.api.conftest import ApiTenant, bearer
from tests.api.conversation import Chat, chat, understood
from tests.api.test_waitlist import joined
from tests.fakes.clock import FakeClock
from tests.fakes.waitlist import RecordingWaitlist
from tests.integration import factories

__all__ = ["chat", "desk"]

PHONE = "+40733000111"
EMAIL = "maria.ionescu@example.ro"
TEXT = "cardiologie marti dimineata"


@dataclass
class Dossier:
    """Everything the system holds about one client (and one other client)."""

    client_id: uuid.UUID
    other_id: uuid.UUID
    session_id: str
    future_id: str
    past_id: uuid.UUID
    hold_id: str
    entry_id: str
    inbox_id: uuid.UUID


async def _scalar(desk: Desk, sql: str, **params: Any) -> Any:
    return await desk.conn.scalar(text(sql), params)


async def _rows(desk: Desk, sql: str, **params: Any) -> list[Any]:
    return list(await desk.conn.execute(text(sql), params))


@pytest.fixture
async def dossier(api: httpx.AsyncClient, chat: Chat, desk: Desk, clock: FakeClock) -> Dossier:
    client = {"phone": PHONE, "email": EMAIL, "name": "Maria Ionescu"}
    await chat.start(client=client, language="ro", consents=["sms", "email"])
    await chat.say(TEXT, understood(service_text="cardiologie"))
    client_id = await _scalar(desk, "SELECT id FROM clients WHERE phone_e164 = :p", p=PHONE)
    thread = await _scalar(
        desk, "SELECT graph_thread_id FROM sessions WHERE id = :s", s=chat.session_id
    )
    await desk.conn.execute(
        text(
            "INSERT INTO langgraph.checkpoints (thread_id, checkpoint_id, checkpoint) "
            "VALUES (:t, '1', '{}')"
        ),
        {"t": thread},
    )
    # A future booking made with an Idempotency-Key (its stored response names the client).
    hold_id = await held(api, desk, local(TUESDAY, 10), client=client)
    key = {"Idempotency-Key": str(uuid.uuid4())}
    future = await commit(
        api,
        desk,
        hold_id,
        headers=desk.tenant.headers() | key,
        booking_data={},
        consents=["sms"],
    )
    assert future.status_code == 201, future.text
    past_start = clock.now() - timedelta(days=40)
    past_id = await desk.booked(
        past_start,
        client_id,
        status="completed",
        booking_data={"symptoms": "palpitations"},
        payment_reference="INV-77",
    )
    live_hold = await held(api, desk, local(TUESDAY, 11), client=client)
    entry_id = await joined(api, desk, PHONE)
    item = await inbox.create_item(
        desk.conn,
        desk.tenant.company_id,
        "handoff",
        "Maria Ionescu asked about parking",
        clock.now(),
        client_id=client_id,
    )
    other = await factories.create_client(desk.conn, desk.tenant.company_id, name="Other")
    await desk.booked(local(TUESDAY, 9, 30), other)
    return Dossier(
        client_id, other, chat.session_id, future.json()["id"], past_id, live_hold, entry_id, item
    )


def _export_url(client_id: uuid.UUID) -> str:
    return f"/v1/clients/{client_id}/export"


def _erasure_url(client_id: uuid.UUID) -> str:
    return f"/v1/clients/{client_id}/erasure"


# --- Export ----------------------------------------------------------------------------------


async def test_T_P9_04_export_returns_all_client_data(
    api: httpx.AsyncClient, desk: Desk, dossier: Dossier
) -> None:
    response = await api.get(_export_url(dossier.client_id), headers=desk.tenant.headers())

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["client"]["id"] == str(dossier.client_id)
    assert data["client"]["phone"] == PHONE
    assert data["client"]["email"] == EMAIL
    assert data["client"]["name"] == "Maria Ionescu"
    assert {c["channel"] for c in data["consents"]} == {"sms", "email"}
    appointments = {a["id"]: a for a in data["appointments"]}
    assert {dossier.future_id, str(dossier.past_id), dossier.hold_id} <= appointments.keys()
    assert appointments[str(dossier.past_id)]["booking_data"] == {"symptoms": "palpitations"}
    assert appointments[dossier.future_id]["events"][0]["to_status"] == "held"
    (entry,) = data["waitlist_entries"]
    assert entry["id"] == dossier.entry_id
    assert "offers" in entry
    (session,) = data["sessions"]
    assert session["id"] == dossier.session_id
    assert TEXT in [m["content"] for m in session["messages"]]
    assert {n["template_key"] for n in data["notifications"]} >= {"booking_confirmed"}
    assert [i["id"] for i in data["inbox_items"]] == [str(dossier.inbox_id)]
    assert data["exported_at"]
    dumped = response.text
    assert "code_hash" not in dumped
    assert "token_hash" not in dumped
    assert "Other" not in dumped


async def test_T_P9_04_export_and_erasure_need_an_admin_user_token(
    api: httpx.AsyncClient, desk: Desk, dossier: Dossier
) -> None:
    key = await desk.tenant.api_key(("admin", "staff", "booking", "conversation"))
    for request in (
        api.get(_export_url(dossier.client_id), headers=bearer(key)),
        api.post(_erasure_url(dossier.client_id), headers=bearer(key)),
    ):
        response = await request
        assert response.status_code == 403
        assert response.json()["code"] == "user_token_required"
    staff = desk.tenant.headers(("staff",))
    response = await api.get(_export_url(dossier.client_id), headers=staff)
    assert response.json()["code"] == "insufficient_scope"


async def test_T_P9_04_other_company_cannot_export_or_erase(
    api: httpx.AsyncClient, desk: Desk, dossier: Dossier, tenant_b: ApiTenant
) -> None:
    for request in (
        api.get(_export_url(dossier.client_id), headers=tenant_b.headers()),
        api.post(_erasure_url(dossier.client_id), headers=tenant_b.headers()),
    ):
        assert (await request).status_code == 404
    unknown = uuid.uuid4()
    assert (await api.get(_export_url(unknown), headers=desk.tenant.headers())).status_code == 404
    response = await api.post(_erasure_url(unknown), headers=desk.tenant.headers())
    assert response.status_code == 404


# --- Erasure ---------------------------------------------------------------------------------


async def test_T_P9_04_erasure_removes_and_anonymises_client_data(
    api: httpx.AsyncClient, desk: Desk, dossier: Dossier, waitlist: RecordingWaitlist
) -> None:
    response = await api.post(_erasure_url(dossier.client_id), headers=desk.tenant.headers())

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["client_id"] == str(dossier.client_id)
    assert body["appointments_cancelled"] == 1
    assert body["holds_released"] == 1
    assert body["appointments_anonymised"] == 3
    assert body["sessions_deleted"] == 1
    assert body["waitlist_entries_deleted"] == 1
    c = dossier.client_id
    for table in ("clients", "client_consents", "client_verifications", "client_tokens"):
        column = "id" if table == "clients" else "client_id"
        assert await _scalar(desk, f"SELECT count(*) FROM {table} WHERE {column} = :c", c=c) == 0
    assert await _scalar(desk, "SELECT count(*) FROM sessions WHERE client_id = :c", c=c) == 0
    messages = "SELECT count(*) FROM messages WHERE session_id = :s"
    assert await _scalar(desk, messages, s=dossier.session_id) == 0
    assert await _scalar(desk, "SELECT count(*) FROM langgraph.checkpoints") == 0
    assert (
        await _scalar(desk, "SELECT count(*) FROM waitlist_entries WHERE client_id = :c", c=c) == 0
    )
    notes = "SELECT count(*) FROM notifications WHERE client_id = :c OR recipient IN (:p, :e)"
    assert await _scalar(desk, notes, c=c, p=PHONE, e=EMAIL) == 0
    idempotency = "SELECT count(*) FROM idempotency_keys WHERE strpos(response_body::text, :c) > 0"
    assert await _scalar(desk, idempotency, c=str(c)) == 0

    rows = {str(r.id): r for r in await _rows(desk, "SELECT * FROM appointments")}
    for appointment_id in (dossier.future_id, str(dossier.past_id), dossier.hold_id):
        row = rows[appointment_id]
        assert row.client_id is None
        assert row.booking_data == {}
        assert row.payment_reference is None
        assert row.session_id is None
        assert row.anonymised_at is not None
    assert (rows[dossier.future_id].status, rows[dossier.future_id].cancel_reason) == (
        "cancelled",
        "staff_request",
    )
    assert rows[dossier.hold_id].status == "expired"
    assert rows[str(dossier.past_id)].status == "completed"  # history kept, anonymised
    assert {str(a["id"]) for a in waitlist.freed} == {dossier.future_id, dossier.hold_id}
    reminders = "SELECT status FROM reminders WHERE appointment_id = :a"
    assert set((await desk.conn.scalars(text(reminders), {"a": dossier.future_id})).all()) <= {
        "cancelled"
    }
    (item,) = await _rows(desk, "SELECT * FROM inbox_items WHERE id = :i", i=dossier.inbox_id)
    assert item.client_id is None
    assert "Maria" not in item.summary
    # Another client of the company is untouched.
    other = "SELECT count(*) FROM appointments WHERE client_id = :o"
    assert await _scalar(desk, other, o=dossier.other_id) == 1


async def test_T_P9_04_erasure_is_idempotent(
    api: httpx.AsyncClient, desk: Desk, dossier: Dossier, clock: FakeClock
) -> None:
    first = await api.post(_erasure_url(dossier.client_id), headers=desk.tenant.headers())
    clock.advance(timedelta(hours=1))
    second = await api.post(_erasure_url(dossier.client_id), headers=desk.tenant.headers())

    assert first.status_code == second.status_code == 200
    assert second.json() == first.json()
    response = await api.get(_export_url(dossier.client_id), headers=desk.tenant.headers())
    assert response.status_code == 404
    erasures = "SELECT count(*) FROM client_erasures WHERE client_id = :c"
    assert await _scalar(desk, erasures, c=dossier.client_id) == 1


async def test_T_P9_04_erasure_is_not_visible_to_other_companies(
    api: httpx.AsyncClient, desk: Desk, dossier: Dossier, tenant_b: ApiTenant
) -> None:
    await api.post(_erasure_url(dossier.client_id), headers=desk.tenant.headers())
    response = await api.post(_erasure_url(dossier.client_id), headers=tenant_b.headers())
    assert response.status_code == 404
