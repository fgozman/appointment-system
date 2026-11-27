"""Which channels a client notification may use (SPEC 9, BR-12)."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

NOTIFY_CHANNELS = ("whatsapp", "sms", "email")


@dataclass(frozen=True)
class Route:
    channel: str
    to: str


def channel_order(preferred: str | None, fallback: Sequence[str]) -> list[str]:
    """The client's preferred channel first, then the company's fallback order."""
    order = [preferred] if preferred in NOTIFY_CHANNELS else []
    return order + [c for c in fallback if c in NOTIFY_CHANNELS and c not in order]


def contact_for(channel: str, phone: str | None, email: str | None) -> str | None:
    """WhatsApp and SMS need a phone; email an email address (BR-07)."""
    return email if channel == "email" else phone


def routes(
    preferred: str | None,
    fallback: Sequence[str],
    consents: Mapping[str, bool],
    phone: str | None,
    email: str | None,
) -> list[Route]:
    """Channels in order that have recorded consent and a contact."""
    found = []
    for channel in channel_order(preferred, fallback):
        to = contact_for(channel, phone, email)
        if consents.get(channel) and to:
            found.append(Route(channel, to))
    return found
