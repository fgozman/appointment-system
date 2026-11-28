"""GDPR export and erasure of a client (SPEC 14, 10.2 Admin): scope `admin`, user token only
(BR-23: an API key gets 403 `user_token_required`)."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from appointments.api.dependencies import TenantContext, tenant
from appointments.services import gdpr

router = APIRouter(prefix="/v1", tags=["admin"])

UserAdmin = Annotated[TenantContext, Depends(tenant("admin", user_token_required=True))]


class ExportedClient(BaseModel):
    id: UUID
    phone: str | None
    email: str | None
    name: str | None
    language: str | None
    preferred_channel: str | None
    restriction: dict[str, Any] | None
    last_activity_at: datetime | None
    created_at: datetime


class ExportedConsent(BaseModel):
    channel: str
    granted: bool
    source: str
    recorded_at: datetime


class ExportedVerification(BaseModel):
    id: UUID
    channel: str
    attempts: int
    expires_at: datetime
    verified_at: datetime | None
    created_at: datetime


class ExportedEvent(BaseModel):
    from_status: str | None
    to_status: str
    actor_type: str
    channel: str | None
    created_at: datetime


class ExportedReminder(BaseModel):
    offset_minutes: int
    send_at: datetime
    status: str
    sent_at: datetime | None


class ExportedAppointment(BaseModel):
    id: UUID
    reference_code: str
    status: str
    service_id: UUID
    service_name: str
    resource_id: UUID
    resource_name: str
    start: datetime
    end: datetime
    party_size: int | None
    booking_data: dict[str, Any]
    fee_amount: Decimal | None
    fee_currency: str | None
    fee_kind: str | None
    payment_status: str
    paid_amount: Decimal | None
    paid_currency: str | None
    payment_reference: str | None
    booked_at: datetime | None
    confirmed_at: datetime | None
    cancelled_at: datetime | None
    cancel_reason: str | None
    outcome_marked_at: datetime | None
    created_via: str
    created_at: datetime
    events: list[ExportedEvent]
    reminders: list[ExportedReminder]


class ExportedOffer(BaseModel):
    id: UUID
    status: str
    resource_id: UUID
    start: datetime
    end: datetime
    offered_at: datetime
    expires_at: datetime
    responded_at: datetime | None


class ExportedWaitlistEntry(BaseModel):
    id: UUID
    status: str
    service_id: UUID
    resource_id: UUID | None
    from_: datetime = Field(alias="from")
    to: datetime
    preferred_times: list[dict[str, Any]]
    party_size: int | None
    booking_data: dict[str, Any]
    joined_at: datetime
    expires_at: datetime
    offers: list[ExportedOffer]


class ExportedMessage(BaseModel):
    role: str
    content: str
    created_at: datetime


class ExportedSession(BaseModel):
    id: UUID
    channel: str
    language: str | None
    status: str
    started_at: datetime
    ended_at: datetime | None
    messages: list[ExportedMessage]


class ExportedNotification(BaseModel):
    id: UUID
    template_key: str
    channel: str
    recipient: str
    status: str
    created_at: datetime
    sent_at: datetime | None


class ExportedInboxItem(BaseModel):
    id: UUID
    kind: str
    status: str
    summary: str
    created_at: datetime
    closed_at: datetime | None


class ClientExport(BaseModel):
    """Everything held about the client (SPEC 14); no code or token hashes."""

    exported_at: datetime
    client: ExportedClient
    consents: list[ExportedConsent]
    verifications: list[ExportedVerification]
    appointments: list[ExportedAppointment]
    waitlist_entries: list[ExportedWaitlistEntry]
    sessions: list[ExportedSession]
    notifications: list[ExportedNotification]
    inbox_items: list[ExportedInboxItem]


class ClientErasure(BaseModel):
    client_id: UUID
    erased_at: datetime
    holds_released: int
    appointments_cancelled: int
    appointments_anonymised: int
    waitlist_entries_deleted: int
    sessions_deleted: int
    notifications_deleted: int


@router.get("/clients/{client_id}/export", response_model=ClientExport)
async def export_client(client_id: UUID, ctx: UserAdmin) -> Any:
    async with ctx.transaction() as conn:
        return await gdpr.export(conn, client_id, ctx.clock.now())


@router.post("/clients/{client_id}/erasure", response_model=ClientErasure)
async def erase_client(client_id: UUID, ctx: UserAdmin) -> Any:
    """Erases the client at once (SPEC 14): holds released, future appointments cancelled,
    every appointment anonymised, personal data deleted. Repeating it answers the first
    result; an unknown client → 404."""
    services = ctx.services
    async with ctx.transaction() as conn:
        return await gdpr.erase(
            conn,
            ctx.company_id,
            client_id,
            ctx.principal.actor,
            ctx.clock.now(),
            services.waitlist,
            services.notices,
        )
