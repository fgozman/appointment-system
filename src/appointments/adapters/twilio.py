"""Twilio WhatsApp and SMS (`MessagingPort`) over its REST API with httpx.

WhatsApp business-initiated messages use approved Content templates: the template name
(`whatsapp_template_name`, else the key) is the Content template's friendly name, looked up
once and cached 10 minutes; variables are numbered in the order the body uses them. Every
message asks for status callbacks at `/v1/inbound/twilio/status`. Failures raise
`DeliveryError` naming only the HTTP status, never the recipient or content.
"""

import json
from collections.abc import Mapping
from datetime import datetime, timedelta

import httpx

from appointments.ports.clock import Clock
from appointments.ports.messaging import DeliveryError

API = "https://api.twilio.com/2010-04-01"
CONTENT_URL = "https://content.twilio.com/v1/Content"
CONTENT_CACHE = timedelta(minutes=10)
TIMEOUT = httpx.Timeout(10.0)


class TwilioMessaging:
    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        account_sid: str,
        auth_token: str,
        whatsapp_from: str,
        sms_from: str,
        status_callback_url: str,
        clock: Clock,
    ) -> None:
        self._http = http
        self._auth = httpx.BasicAuth(account_sid, auth_token)
        self._messages_url = f"{API}/Accounts/{account_sid}/Messages.json"
        self._whatsapp_from = whatsapp_from
        self._sms_from = sms_from
        self._status_url = status_callback_url
        self._clock = clock
        self._content: dict[str, str] = {}
        self._content_loaded_at: datetime | None = None

    async def send_sms(self, to: str, text: str) -> str:
        return await self._send({"To": to, "From": self._sms_from, "Body": text})

    async def send_whatsapp_text(self, to: str, text: str) -> str:
        """Free-form text: only inside the 24-hour window the client's message opened."""
        return await self._send(
            {"To": f"whatsapp:{to}", "From": f"whatsapp:{self._whatsapp_from}", "Body": text}
        )

    async def send_whatsapp(self, to: str, template: str, variables: Mapping[str, str]) -> str:
        content_sid = (await self._templates()).get(template)
        if content_sid is None:
            raise DeliveryError("no approved WhatsApp template with that name")
        numbered = {str(i): value for i, value in enumerate(variables.values(), start=1)}
        return await self._send(
            {
                "To": f"whatsapp:{to}",
                "From": f"whatsapp:{self._whatsapp_from}",
                "ContentSid": content_sid,
                "ContentVariables": json.dumps(numbered),
            }
        )

    async def _send(self, data: dict[str, str]) -> str:
        response = await self._request(
            "POST", self._messages_url, data | {"StatusCallback": self._status_url}
        )
        sid = response.json().get("sid")
        if not isinstance(sid, str):
            raise DeliveryError("twilio answered without a message sid")
        return sid

    async def _templates(self) -> dict[str, str]:
        now = self._clock.now()
        if self._content_loaded_at is None or now - self._content_loaded_at >= CONTENT_CACHE:
            response = await self._request("GET", CONTENT_URL, params={"PageSize": "500"})
            self._content = {
                c["friendly_name"]: c["sid"] for c in response.json().get("contents", [])
            }
            self._content_loaded_at = now
        return self._content

    async def _request(
        self,
        method: str,
        url: str,
        data: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
    ) -> httpx.Response:
        try:
            response = await self._http.request(
                method, url, data=data, params=params, auth=self._auth, timeout=TIMEOUT
            )
        except httpx.HTTPError as error:
            raise DeliveryError(f"twilio unreachable ({type(error).__name__})") from None
        if response.is_error:
            raise DeliveryError(f"twilio HTTP {response.status_code}")
        return response
