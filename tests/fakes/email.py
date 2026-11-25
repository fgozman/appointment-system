from dataclasses import dataclass

from appointments.ports.messaging import DeliveryError


@dataclass(frozen=True)
class SentEmail:
    to: str
    subject: str
    body: str


class FakeEmail:
    """Records sent emails; `failing = True` makes every send fail."""

    def __init__(self) -> None:
        self.sent: list[SentEmail] = []
        self.failing = False

    async def send(self, to: str, subject: str, body: str) -> str:
        if self.failing:
            raise DeliveryError("email unavailable")
        self.sent.append(SentEmail(to, subject, body))
        return f"fake-email-{len(self.sent)}"
