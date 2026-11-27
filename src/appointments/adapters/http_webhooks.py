"""Webhook sender over httpx: 10 s timeout, no redirects (a redirect is not delivery)."""

from collections.abc import Mapping

import httpx

from appointments.ports.webhooks import WebhookSendError

TIMEOUT = httpx.Timeout(10.0)


class HttpWebhookSender:
    def __init__(self, http: httpx.AsyncClient) -> None:
        self._http = http

    async def post(self, url: str, body: bytes, headers: Mapping[str, str]) -> int:
        try:
            response = await self._http.post(
                url, content=body, headers=dict(headers), timeout=TIMEOUT, follow_redirects=False
            )
        except httpx.HTTPError as error:
            raise WebhookSendError(type(error).__name__) from None
        return response.status_code
