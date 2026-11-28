"""T-P9-02: a log scan over the main flows finds no phone numbers, emails or message text
(SPEC 13, AGENTS.md safety rules). Logs are read as the process writes them (JSON on stdout,
INFO and above)."""

import json
import logging
import re
import uuid
from typing import Any

import httpx
import pytest

from appointments.worker.runner import Worker
from tests.api.booking import PHONE, TUESDAY, Desk, commit, desk, held, local
from tests.api.conversation import Chat, chat, understood
from tests.api.test_inbound_sessions import inbound
from tests.fakes.messaging import FakeMessaging
from tests.integration import factories

__all__ = ["chat", "desk"]

EMAIL = "ana.pop@example.ro"
TEXTS = ("vreau cardiologie marti dimineata", "Hello, do you have parking near the clinic")
PHONE_PATTERN = re.compile(r"\+?\d[\d ().-]{7,}\d")
EMAIL_PATTERN = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def _lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    out = capsys.readouterr().out
    return [json.loads(line) for line in out.splitlines() if line.startswith("{")]


def _assert_private(lines: list[dict[str, Any]], *texts: str) -> None:
    assert lines, "expected log output"
    for line in lines:
        dumped = json.dumps(line, ensure_ascii=False)
        scrubbed = dumped.replace(line.get("timestamp", ""), "")
        for value in (line.get("request_id"), *[v for v in line.values() if _is_uuid(v)]):
            scrubbed = scrubbed.replace(str(value), "")
        assert not PHONE_PATTERN.search(scrubbed), dumped
        assert not EMAIL_PATTERN.search(scrubbed), dumped
        for text in texts:
            assert text not in dumped, dumped


def _is_uuid(value: object) -> bool:
    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


async def test_T_P9_02_main_flows_log_no_contacts_or_message_text(
    api: httpx.AsyncClient,
    chat: Chat,
    desk: Desk,
    worker: Worker,
    messaging: FakeMessaging,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    capsys.readouterr()
    # Conversation: start with contacts, free text, a model that is unavailable, a question.
    await chat.start(client={"phone": PHONE, "email": EMAIL, "name": "Ana Pop"}, language="ro")
    await chat.say(TEXTS[0], understood(service_text="cardiologie", part_of_day="morning"))
    chat.models.unavailable.add("understand_message")
    await chat.say(TEXTS[1])
    # Booking with consents, then the worker sends the confirmation; one channel fails.
    messaging.fail("sms")
    hold_id = await held(api, desk, local(TUESDAY, 11, 30), client={"phone": PHONE, "email": EMAIL})
    booked = await commit(api, desk, hold_id, consents=["sms", "email"], preferred_channel="sms")
    assert booked.status_code == 201, booked.text
    await worker.run_once()
    # One-time code for the phone, a client search by phone, inbound WhatsApp text.
    otp = {"channel": "sms", "phone": PHONE}
    await api.post("/v1/client-verifications", json=otp, headers=chat.headers)
    await api.get("/v1/clients", params={"phone": PHONE}, headers=desk.tenant.headers(("staff",)))
    await inbound(api, TEXTS[1])
    await inbound(api, TEXTS[0], phone="+40799999999")  # unknown phone: ignored, logged

    _assert_private(_lines(capsys), *TEXTS, "Ana Pop")
    # The code itself logs ids only: raw records, before the formatter masks anything.
    raw = [_raw(record) for record in caplog.records]
    _assert_private(raw, *TEXTS, "Ana Pop")


def _raw(record: logging.LogRecord) -> dict[str, Any]:
    standard = vars(logging.makeLogRecord({})).keys() | {"message", "asctime"}
    extras = {k: str(v) for k, v in vars(record).items() if k not in standard}
    return {"message": record.getMessage(), **extras}


async def test_T_P9_02_exception_text_is_scrubbed(
    desk: Desk, worker: Worker, capsys: pytest.CaptureFixture[str]
) -> None:
    """Database errors quote values (`DETAIL: Key (phone_e164)=(+40…)`): a failing job's
    traceback must not carry them."""

    async def failing(conn: Any, deps: Any) -> bool:
        raise RuntimeError(f"Key (phone_e164, email)=({PHONE}, {EMAIL}) already exists")

    capsys.readouterr()
    await Worker(worker._database, worker.deps, jobs=(("failing", failing),)).run_once()
    lines = _lines(capsys)
    assert any(line["message"] == "job failed" and "exception" in line for line in lines)
    _assert_private(lines)


def test_T_P9_02_message_arguments_are_scrubbed(capsys: pytest.CaptureFixture[str]) -> None:
    from appointments.observability.logging import configure_logging

    configure_logging("INFO")
    logging.getLogger("appointments.test").warning("send to %s / %s failed", PHONE, EMAIL)
    lines = _lines(capsys)
    _assert_private(lines)
    assert "[phone]" in lines[0]["message"]
    assert "[email]" in lines[0]["message"]


def test_T_P9_02_http_client_request_lines_are_not_logged(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """httpx logs every request URL at INFO, query string included (e.g. an IdP user
    search by email)."""
    from appointments.observability.logging import configure_logging

    configure_logging("INFO")
    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
    assert not logging.getLogger("httpcore").isEnabledFor(logging.INFO)


async def test_T_P9_02_factories_client_with_contacts_is_not_logged_by_reads(
    api: httpx.AsyncClient, desk: Desk, capsys: pytest.CaptureFixture[str]
) -> None:
    client_id = await factories.create_client(
        desk.conn, desk.tenant.company_id, phone_e164=PHONE, email=EMAIL, name="Ana Pop"
    )
    capsys.readouterr()
    staff = desk.tenant.headers(("staff",))
    assert (await api.get(f"/v1/clients/{client_id}", headers=staff)).status_code == 200
    _assert_private(_lines(capsys), "Ana Pop")
