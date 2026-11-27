"""Messaging and email until the Twilio and Brevo adapters exist (Phase 5): every send
fails with `DeliveryError`, so nothing leaves the system by accident."""

from collections.abc import Mapping

from appointments.ports.messaging import DeliveryError


class UnconfiguredMessaging:
    async def send_whatsapp(self, to: str, template: str, variables: Mapping[str, str]) -> str:
        raise DeliveryError("no messaging provider configured")

    async def send_whatsapp_text(self, to: str, text: str) -> str:
        raise DeliveryError("no messaging provider configured")

    async def send_sms(self, to: str, text: str) -> str:
        raise DeliveryError("no messaging provider configured")


class UnconfiguredEmail:
    async def send(self, to: str, subject: str, body: str) -> str:
        raise DeliveryError("no email provider configured")
