from collections.abc import Mapping
from dataclasses import dataclass, field

from appointments.ports.messaging import DeliveryError


@dataclass(frozen=True)
class SentMessage:
    channel: str  # "whatsapp" or "sms"
    to: str
    text: str = ""
    template: str | None = None
    variables: Mapping[str, str] = field(default_factory=dict)


class FakeMessaging:
    """Records sent messages; `fail("sms")` makes that channel fail, `fail()` heals all."""

    def __init__(self) -> None:
        self.sent: list[SentMessage] = []
        self._failing: set[str] = set()

    def fail(self, *channels: str) -> None:
        self._failing = set(channels)

    def _record(self, message: SentMessage) -> str:
        if message.channel in self._failing:
            raise DeliveryError(f"{message.channel} unavailable")
        self.sent.append(message)
        return f"fake-{message.channel}-{len(self.sent)}"

    async def send_whatsapp(self, to: str, template: str, variables: Mapping[str, str]) -> str:
        return self._record(SentMessage("whatsapp", to, template=template, variables=variables))

    async def send_whatsapp_text(self, to: str, text: str) -> str:
        """A free-form reply inside the client's 24-hour window."""
        return self._record(SentMessage("whatsapp", to, text=text))

    async def send_sms(self, to: str, text: str) -> str:
        return self._record(SentMessage("sms", to, text=text))
