"""Email (SPEC 4.3 `EmailPort`); Brevo arrives in Phase 5."""

from typing import Protocol


class EmailPort(Protocol):
    async def send(self, to: str, subject: str, body: str) -> str:
        """Returns the provider message id; raises `DeliveryError` on failure."""
        ...
