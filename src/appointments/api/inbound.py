"""Inbound provider callbacks (SPEC 10.2 Inbound): no API key; Twilio requests are verified
by `X-Twilio-Signature` over `PUBLIC_BASE_URL` + path, Brevo events by the configured token
(`Authorization: Bearer`). A bad or missing proof is 403 `unauthorized`; accepted callbacks
answer 204 (Twilio: no reply message)."""

import hmac
from typing import Annotated, Any
from urllib.parse import parse_qsl

from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy import text

from appointments.adapters import twilio_signature
from appointments.api.dependencies import ServicesDep
from appointments.config import Settings
from appointments.container import Services
from appointments.errors import AppError
from appointments.services import inbound, notifications
from appointments.services.inbound import InboundMessage, RouteDeps

router = APIRouter(prefix="/v1/inbound", tags=["inbound"])

FORM_BODY: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {
            "application/x-www-form-urlencoded": {
                "schema": {"type": "object", "additionalProperties": {"type": "string"}}
            }
        },
    }
}
DOCUMENTED: dict[int | str, dict[str, Any]] = {204: {"description": "Accepted"}}
# Brevo transactional email events → provider statuses understood by the outbox.
BREVO_EVENTS = {
    "delivered": "delivered",
    "opened": "read",
    "unique_opened": "read",
    "click": "read",
    "soft_bounce": "failed",
    "hard_bounce": "failed",
    "blocked": "failed",
    "invalid_email": "failed",
    "error": "failed",
}


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


SettingsDep = Annotated[Settings, Depends(_settings)]


def _refused() -> AppError:
    return AppError(403, "unauthorized", "the callback could not be verified")


async def _twilio_form(
    request: Request,
    settings: SettingsDep,
    x_twilio_signature: Annotated[str | None, Header()] = None,
) -> dict[str, str]:
    form = dict(parse_qsl((await request.body()).decode(), keep_blank_values=True))
    url = settings.public_base_url.rstrip("/") + request.url.path
    if request.url.query:
        url += "?" + request.url.query
    if not twilio_signature.is_valid(settings.twilio_auth_token, url, form, x_twilio_signature):
        raise _refused()
    return form


TwilioForm = Annotated[dict[str, str], Depends(_twilio_form)]


@router.post("/twilio/messages", status_code=204, responses=DOCUMENTED, openapi_extra=FORM_BODY)
async def twilio_message(form: TwilioForm, services: ServicesDep) -> Response:
    """A WhatsApp/SMS message from a client: a reminder or waitlist offer reply, or a
    conversation turn (started or continued); replies go back on the same channel."""
    found = twilio_signature.sender(form.get("From", ""))
    if found is not None:
        channel, phone = found
        message = InboundMessage(
            channel,  # type: ignore[arg-type]
            phone,
            form.get("Body") or None,
            form.get("ButtonPayload") or None,
        )
        deps = RouteDeps(
            services.notices,
            services.waitlist,
            services.chat_models,
            services.conversations,
            services.messaging,
            services.random,
        )
        await inbound.route_message(services.database, message, services.clock.now(), deps)
    return Response(status_code=204)


@router.post("/twilio/status", status_code=204, responses=DOCUMENTED, openapi_extra=FORM_BODY)
async def twilio_status(form: TwilioForm, services: ServicesDep) -> Response:
    """Delivery status; `failed`/`undelivered` fall back to the next channel (SPEC 9)."""
    await _apply_status(services, form.get("MessageSid", ""), form.get("MessageStatus", ""))
    return Response(status_code=204)


@router.post("/brevo/events", status_code=204, responses=DOCUMENTED)
async def brevo_event(
    event: dict[str, Any],
    services: ServicesDep,
    settings: SettingsDep,
    authorization: Annotated[str | None, Header()] = None,
) -> Response:
    """Email delivered, opened (counts as delivered) or bounced (falls back)."""
    token = settings.brevo_webhook_token
    scheme, _, given = (authorization or "").partition(" ")
    # bytes: compare_digest refuses non-ASCII str (headers decode as latin-1)
    if not token or scheme != "Bearer" or not hmac.compare_digest(given.encode(), token.encode()):
        raise _refused()
    status = BREVO_EVENTS.get(str(event.get("event", "")))
    message_id = event.get("message-id")
    if status is not None and isinstance(message_id, str):
        await _apply_status(services, message_id, status)
    return Response(status_code=204)


async def _apply_status(services: Services, provider_message_id: str, status: str) -> None:
    if not provider_message_id:
        return
    async with services.database.auth() as conn:
        company_id = await conn.scalar(
            text("SELECT inbound_notification_company(:id)"), {"id": provider_message_id}
        )
    if company_id is None:
        return
    async with services.database.tenant(company_id) as conn:
        await notifications.apply_status(conn, provider_message_id, status, services.clock.now())
