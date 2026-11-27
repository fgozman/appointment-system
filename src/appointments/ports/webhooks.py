"""Outgoing webhook HTTP calls (SPEC 10.2 Outgoing webhooks)."""

from collections.abc import Mapping
from typing import Protocol


class WebhookSendError(Exception):
    """No HTTP response (connection refused, timeout ...)."""


class WebhookSender(Protocol):
    async def post(self, url: str, body: bytes, headers: Mapping[str, str]) -> int:
        """Returns the response status; raises `WebhookSendError` without a response."""
        ...
