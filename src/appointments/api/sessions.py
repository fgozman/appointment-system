"""Conversation API (SPEC 10.2 Conversation; scope `conversation`, reads also `staff`)."""

from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from appointments.api.availability import Fee, Slot
from appointments.api.client_access import ClientTokenHeader
from appointments.api.dependencies import TenantContext, tenant
from appointments.api.holds import ClientIn
from appointments.api.idempotency import IdempotencyKey, run_once
from appointments.domain.policies import Language, unique
from appointments.services.sessions import StartRequest, TurnResult

router = APIRouter(prefix="/v1", tags=["conversation"])

Conversation = Annotated[TenantContext, Depends(tenant("conversation"))]
ConversationOrStaff = Annotated[TenantContext, Depends(tenant("conversation", "staff"))]
Channel = Literal["whatsapp", "sms", "email"]
SessionStatus = Literal["open", "closed", "handed_off", "expired"]


class SessionStart(BaseModel):
    """The client is found by phone, else email, else created (Flow A 1). `language`
    defaults to the client's, else the company's default language."""

    model_config = ConfigDict(extra="forbid")

    channel: Literal["chat", "whatsapp", "sms", "email"]
    client: ClientIn
    language: Language | None = None
    first_message: Annotated[str, Field(min_length=1, max_length=2000)] | None = None
    preferred_channel: Channel | None = Field(default=None, description="Stored on the client")
    consents: Annotated[list[Channel], AfterValidator(unique)] = Field(
        default_factory=list,
        description="Channels the client consents to be messaged on (BR-12); recorded "
        "with source `conversation`",
    )


class SessionMessage(BaseModel):
    """Free text, or the id of a quick reply offered in the previous turn."""

    model_config = ConfigDict(extra="forbid")

    text: Annotated[str, Field(min_length=1, max_length=2000)] | None = None
    quick_reply_id: Annotated[str, Field(min_length=1, max_length=100)] | None = None

    @model_validator(mode="after")
    def _one(self) -> Self:
        if (self.text is None) == (self.quick_reply_id is None):
            raise ValueError("give either text or quick_reply_id")
        return self


class SessionOut(BaseModel):
    id: UUID
    status: SessionStatus
    channel: Literal["whatsapp", "sms", "email", "chat", "api"]
    language: str | None
    client_id: UUID | None
    turns: int
    started_at: datetime
    last_activity_at: datetime
    ended_at: datetime | None


class TurnMessage(BaseModel):
    role: Literal["assistant"]
    text: str


class QuickReply(BaseModel):
    id: str
    label: str
    group: str | None = None  # slots: the resource, so its name is shown once over its times


class SlotOption(Slot):
    quick_reply_id: str


class Summary(BaseModel):
    """What the client confirms (Flow A 8); times in the company time zone."""

    service: str
    resource: str
    start: datetime
    end: datetime
    time_zone: str
    location: str | None
    fee: Fee | None
    contact: str
    cancellation_cutoff_minutes: int


class TurnAppointment(BaseModel):
    id: UUID
    reference_code: str
    status: str
    start: datetime
    end: datetime
    time_zone: str


class SessionTurn(BaseModel):
    """The assistant's messages for this turn and what the client can answer with: quick
    replies (slots are quick replies too), the summary to confirm, the booked appointment."""

    session: SessionOut
    messages: list[TurnMessage]
    quick_replies: list[QuickReply]
    slots: list[SlotOption]
    stay_options: list[dict[str, Any]]
    fee: Fee | None
    time_zone: str
    summary: Summary | None
    appointment: TurnAppointment | None


class TranscriptMessage(BaseModel):
    role: Literal["client", "assistant", "staff", "system"]
    content: str
    created_at: datetime


class SessionRead(SessionOut):
    messages: list[TranscriptMessage]


def turn_body(found: TurnResult) -> dict[str, Any]:
    state = found.state
    return SessionTurn(
        session=SessionOut.model_validate(found.session),
        messages=[TurnMessage(role="assistant", text=t) for t in found.texts],
        quick_replies=[QuickReply.model_validate(q) for q in state.get("labels", [])],
        slots=[SlotOption.model_validate(s) for s in state.get("slots", [])],
        stay_options=[],
        fee=state.get("fee"),
        time_zone=found.time_zone,
        summary=state.get("summary"),
        appointment=state.get("appointment"),
    ).model_dump(mode="json")


@router.post("/sessions", response_model=SessionTurn, status_code=201)
async def start_session(
    payload: SessionStart,
    request: Request,
    ctx: Conversation,
    idempotency_key: IdempotencyKey = None,
    x_client_token: ClientTokenHeader = None,
) -> JSONResponse:
    """Flow A 1-2: greets with the company name and the most booked services; a
    `first_message` is answered in the same turn. A blocked client → 422
    `client_restricted` with the company's instructions (BR-15). With the client's
    `X-Client-Token` the client counts as verified and is shown an existing appointment of
    the service (A7); a token of another client → 401."""
    start = StartRequest(
        channel=payload.channel,
        contact=payload.client.contact,
        client_name=payload.client.name,
        language=payload.language,
        first_message=payload.first_message,
        consents=tuple(payload.consents),
        preferred_channel=payload.preferred_channel,
        client_token=x_client_token,
    )

    async def run() -> dict[str, Any]:
        return turn_body(await ctx.services.conversations.start(ctx.company_id, start))

    return await run_once(ctx, request, idempotency_key, payload, run)


@router.post("/sessions/{session_id}/messages", response_model=SessionTurn)
async def send_message(session_id: UUID, payload: SessionMessage, ctx: Conversation) -> Any:
    """One client turn; a finished session → 409 `session_closed`; another turn of the
    session still running → 409 `session_busy`; a `quick_reply_id` not offered in the
    previous turn → 422 `invalid_request`."""
    found = await ctx.services.conversations.message(
        ctx.company_id, session_id, payload.text, payload.quick_reply_id
    )
    return turn_body(found)


@router.get("/sessions/{session_id}", response_model=SessionRead)
async def read_session(session_id: UUID, ctx: ConversationOrStaff) -> Any:
    """The session with its transcript, oldest first."""
    session, messages = await ctx.services.conversations.get(ctx.company_id, session_id)
    return {**session, "messages": messages}


@router.post("/sessions/{session_id}/close", response_model=SessionOut)
async def close_session(session_id: UUID, ctx: Conversation) -> Any:
    """Closes the session and releases its holds; closing again changes nothing."""
    return await ctx.services.conversations.close(ctx.company_id, session_id)
