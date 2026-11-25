"""Until Phase 5 and 7: messaging and email refuse every send; freed capacity is a no-op."""

from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.adapters.unconfigured import UnconfiguredEmail, UnconfiguredMessaging
from appointments.ports.messaging import DeliveryError
from appointments.ports.waitlist import NoWaitlist


async def test_unconfigured_messaging_and_email_refuse_every_send() -> None:
    messaging, email = UnconfiguredMessaging(), UnconfiguredEmail()
    with pytest.raises(DeliveryError):
        await messaging.send_sms("+40721234567", "x")
    with pytest.raises(DeliveryError):
        await messaging.send_whatsapp("+40721234567", "verification_code", {})
    with pytest.raises(DeliveryError):
        await email.send("ana@example.eu", "s", "b")


async def test_no_waitlist_ignores_freed_capacity() -> None:
    conn = cast(AsyncConnection, object())  # never touched
    appointment: dict[str, Any] = {"id": "x"}
    await NoWaitlist().capacity_freed(conn, appointment)  # no error, nothing touched
