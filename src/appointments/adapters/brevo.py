"""Brevo transactional email (`EmailPort`) over its REST API with httpx. Failures raise
`DeliveryError` naming only the HTTP status."""

import httpx

from appointments.ports.messaging import DeliveryError

BREVO_SEND_URL = "https://api.brevo.com/v3/smtp/email"
TIMEOUT = httpx.Timeout(10.0)


class BrevoEmail:
    def __init__(self, http: httpx.AsyncClient, *, api_key: str, sender: str) -> None:
        self._http = http
        self._api_key = api_key
        self._sender = sender

    async def send(self, to: str, subject: str, body: str) -> str:
        payload = {
            "sender": {"email": self._sender},
            "to": [{"email": to}],
            "subject": subject,
            "textContent": body,
        }
        try:
            response = await self._http.post(
                BREVO_SEND_URL, json=payload, headers={"api-key": self._api_key}, timeout=TIMEOUT
            )
        except httpx.HTTPError as error:
            raise DeliveryError(f"brevo unreachable ({type(error).__name__})") from None
        if response.is_error:
            raise DeliveryError(f"brevo HTTP {response.status_code}")
        message_id = response.json().get("messageId")
        if not isinstance(message_id, str):
            raise DeliveryError("brevo answered without a message id")
        return message_id
