"""Configured providers replace the unconfigured adapters (DEPLOYMENT.md 6.1)."""

import httpx

from appointments.adapters.brevo import BrevoEmail
from appointments.adapters.providers import build_email, build_messaging
from appointments.adapters.system_clock import SystemClock
from appointments.adapters.twilio import TwilioMessaging
from appointments.adapters.unconfigured import UnconfiguredEmail, UnconfiguredMessaging
from appointments.config import Settings

DB = "postgresql+asyncpg://nobody:nothing@127.0.0.1:1/none"


def test_P5_unconfigured_until_every_variable_is_set() -> None:
    http = httpx.AsyncClient()
    partial = Settings(database_url=DB, twilio_account_sid="AC1", brevo_api_key="k")
    assert isinstance(build_messaging(partial, http, SystemClock()), UnconfiguredMessaging)
    assert isinstance(build_email(partial, http), UnconfiguredEmail)
    full = Settings(
        database_url=DB,
        twilio_account_sid="AC1",
        twilio_auth_token="t",
        twilio_whatsapp_from="+40700000001",
        twilio_sms_from="+40700000002",
        brevo_api_key="k",
        email_from="noreply@example.eu",
    )
    assert isinstance(build_messaging(full, http, SystemClock()), TwilioMessaging)
    assert isinstance(build_email(full, http), BrevoEmail)
