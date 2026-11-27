"""WhatsApp and SMS (SPEC 4.3 `MessagingPort`)."""

from collections.abc import Mapping
from typing import Protocol


class DeliveryError(Exception):
    """The provider refused or failed the send; never carries message content."""


class MessagingPort(Protocol):
    async def send_whatsapp(self, to: str, template: str, variables: Mapping[str, str]) -> str:
        """Send an approved template; returns the provider message id."""
        ...

    async def send_whatsapp_text(self, to: str, text: str) -> str:
        """A free-form reply inside the 24-hour window opened by the client's message
        (conversation replies, Phase 8); returns the provider message id."""
        ...

    async def send_sms(self, to: str, text: str) -> str:
        """Returns the provider message id."""
        ...
