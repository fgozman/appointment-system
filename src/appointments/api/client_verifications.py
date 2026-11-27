"""Client verification by one-time code (SPEC 10.2 Booking; BR-07)."""

from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.api.holds import Booking
from appointments.api.idempotency import IdempotencyKey, create_once
from appointments.api.transactions import in_transaction
from appointments.domain.clients import ClientContact
from appointments.domain.policies import E164, Email
from appointments.errors import AppError
from appointments.services import client_verification as verification

router = APIRouter(prefix="/v1", tags=["booking"])


class VerificationCreate(BaseModel):
    """`sms` and `whatsapp` need `phone`; `email` needs `email`."""

    model_config = ConfigDict(extra="forbid")

    channel: Literal["sms", "whatsapp", "email"]
    phone: E164 | None = None
    email: Email | None = None

    @model_validator(mode="after")
    def _contact_for_channel(self) -> Self:
        needed = self.email if self.channel == "email" else self.phone
        if needed is None:
            field = "email" if self.channel == "email" else "phone"
            raise ValueError(f"channel {self.channel} needs {field}")
        return self

    @property
    def contact(self) -> ClientContact:
        if self.channel == "email":
            return ClientContact(None, self.email)
        return ClientContact(self.phone, None)


class Verification(BaseModel):
    """The same answer whether or not the client exists."""

    id: UUID
    expires_at: datetime


class CodeCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: Annotated[str, Field(pattern=r"^[0-9]{6}$")]


class ClientToken(BaseModel):
    """Send as `X-Client-Token` to read or change this client's appointments."""

    client_token: str
    client_id: UUID
    expires_at: datetime


@router.post("/client-verifications", response_model=Verification, status_code=201)
async def create_verification(
    payload: VerificationCreate,
    request: Request,
    ctx: Booking,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Sends a 6-digit code valid 10 minutes to a known client on the requested channel.
    At most 3 requests per phone (or email) per 10-minute window, known or not → 429
    `rate_limited` with `Retry-After`."""
    contact = payload.contact.phone_e164 or payload.contact.email or ""
    retry_after = ctx.services.otp_limiter.hit(
        f"{ctx.company_id}:{contact}", verification.CODES_PER_WINDOW
    )
    if retry_after is not None:
        raise AppError(
            429,
            "rate_limited",
            "too many codes requested for this contact",
            headers={"Retry-After": str(retry_after)},
        )
    requested: list[verification.CodeRequested] = []

    async def create(conn: AsyncConnection) -> dict[str, Any]:
        found = await verification.request_code(
            conn,
            ctx.company_id,
            payload.channel,
            payload.contact,
            ctx.clock.now(),
            ctx.services.random,
        )
        requested.append(found)
        return Verification(id=found.id, expires_at=found.expires_at).model_dump(mode="json")

    response = await create_once(ctx, request, idempotency_key, payload, create)
    for found in requested:  # empty on an idempotent replay: nothing is sent again
        if found.delivery is not None:
            await verification.deliver(found.delivery, ctx.services.messaging, ctx.services.email)
    return response


@router.post(
    "/client-verifications/{verification_id}/check", response_model=ClientToken, status_code=200
)
async def check_verification(verification_id: UUID, payload: CodeCheck, ctx: Booking) -> Any:
    """422 `code_invalid` (wrong, used, unknown, or after 5 attempts) or `code_expired`."""

    async def check(conn: AsyncConnection) -> verification.ClientTokenIssued:
        return await verification.check_code(
            conn,
            ctx.company_id,
            verification_id,
            payload.code,
            ctx.clock.now(),
            ctx.services.random,
        )

    issued = await in_transaction(ctx, check)
    return ClientToken(
        client_token=issued.client_token, client_id=issued.client_id, expires_at=issued.expires_at
    )
