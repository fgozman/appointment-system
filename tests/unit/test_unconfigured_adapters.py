"""Unconfigured providers: messaging and email refuse every send (DEPLOYMENT.md 6.1)."""

import pytest

from appointments.adapters.unconfigured import UnconfiguredEmail, UnconfiguredMessaging
from appointments.ports.messaging import DeliveryError


async def test_unconfigured_messaging_and_email_refuse_every_send() -> None:
    messaging, email = UnconfiguredMessaging(), UnconfiguredEmail()
    with pytest.raises(DeliveryError):
        await messaging.send_sms("+40721234567", "x")
    with pytest.raises(DeliveryError):
        await messaging.send_whatsapp("+40721234567", "verification_code", {})
    with pytest.raises(DeliveryError):
        await email.send("ana@example.eu", "s", "b")
