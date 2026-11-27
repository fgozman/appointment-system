"""Messaging and email adapters from settings: Twilio and Brevo once every variable they
need is set, else the unconfigured adapters that refuse every send."""

import httpx

from appointments.adapters.brevo import BrevoEmail
from appointments.adapters.twilio import TwilioMessaging
from appointments.adapters.unconfigured import UnconfiguredEmail, UnconfiguredMessaging
from appointments.config import Settings
from appointments.ports.clock import Clock
from appointments.ports.email import EmailPort
from appointments.ports.messaging import MessagingPort

STATUS_CALLBACK_PATH = "/v1/inbound/twilio/status"


def build_messaging(settings: Settings, http: httpx.AsyncClient, clock: Clock) -> MessagingPort:
    needed = (
        settings.twilio_account_sid,
        settings.twilio_auth_token,
        settings.twilio_whatsapp_from,
        settings.twilio_sms_from,
    )
    if not all(needed):
        return UnconfiguredMessaging()
    return TwilioMessaging(
        http,
        account_sid=settings.twilio_account_sid,
        auth_token=settings.twilio_auth_token,
        whatsapp_from=settings.twilio_whatsapp_from,
        sms_from=settings.twilio_sms_from,
        status_callback_url=settings.public_base_url.rstrip("/") + STATUS_CALLBACK_PATH,
        clock=clock,
    )


def build_email(settings: Settings, http: httpx.AsyncClient) -> EmailPort:
    if not (settings.brevo_api_key and settings.email_from):
        return UnconfiguredEmail()
    return BrevoEmail(http, api_key=settings.brevo_api_key, sender=settings.email_from)
