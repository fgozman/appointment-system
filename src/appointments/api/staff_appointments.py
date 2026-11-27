"""Staff API on appointments (SPEC 10.2 Staff; scope `staff`): outcomes, payment, search
and the audit trail."""

from datetime import date, datetime, time, timedelta
from typing import Annotated, Any, Literal, Self
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from appointments.api.appointments import (
    Appointment,
    IfMatch,
    Paid,
    appointment_out,
    expected_version,
)
from appointments.api.appointments import appointment_body as body
from appointments.api.dependencies import TenantContext, tenant
from appointments.api.pagination import Cursor, Limit, Page, decode_cursor, page
from appointments.services import notifications, staff_appointments

router = APIRouter(prefix="/v1", tags=["staff"])

Staff = Annotated[TenantContext, Depends(tenant("staff"))]
StaffOrAdmin = Annotated[TenantContext, Depends(tenant("staff", "admin"))]


class OutcomeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: Literal["completed", "no_show"]


class PaymentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["unpaid", "partly_paid", "paid", "refunded"]
    paid: Paid | None = Field(
        default=None, description="Required for `partly_paid` and `paid`; none for `unpaid`"
    )
    reference: str | None = Field(default=None, max_length=200)


class AppointmentEventOut(BaseModel):
    id: UUID
    from_status: str | None
    to_status: str
    actor_type: Literal["client", "company_user", "api_key", "system"]
    actor_id: str | None
    channel: Literal["whatsapp", "sms", "email", "chat", "api"] | None
    detail: dict[str, Any]
    created_at: datetime


@router.post("/appointments/{appointment_id}/outcome", response_model=Appointment)
async def mark_outcome(
    appointment_id: UUID, payload: OutcomeIn, ctx: Staff, if_match: IfMatch = None
) -> Any:
    """Mark a `booked`/`confirmed` appointment `completed` or `no_show` at or after its start;
    422 `not_yet_started`, `already_marked`; 409 `invalid_transition`."""
    version = expected_version(if_match)
    async with ctx.transaction() as conn:
        found = await staff_appointments.mark_outcome(
            conn, appointment_id, payload.outcome, version, ctx.principal.actor, ctx.clock.now()
        )
    return body(found)


@router.put("/appointments/{appointment_id}/payment", response_model=Appointment)
async def set_payment(
    appointment_id: UUID, payload: PaymentIn, ctx: Staff, if_match: IfMatch = None
) -> Any:
    """Record the payment status (BR-14; no payment processing). `paid.currency` must be the
    fee's currency; held and expired appointments → 409 `invalid_transition`."""
    version = expected_version(if_match)
    paid = payload.paid
    payment = staff_appointments.Payment(
        payload.status,
        paid.amount if paid else None,
        paid.currency if paid else None,
        payload.reference,
    )
    async with ctx.transaction() as conn:
        found = await staff_appointments.set_payment(
            conn, appointment_id, payment, version, ctx.clock.now()
        )
    return body(found)


@router.get("/appointments/{appointment_id}/events", response_model=Page[AppointmentEventOut])
async def appointment_events(
    appointment_id: UUID, ctx: StaffOrAdmin, limit: Limit = 50, cursor: Cursor = None
) -> Any:
    """Audit trail of status changes, oldest first."""
    after = decode_cursor(cursor, (datetime, UUID))
    async with ctx.transaction() as conn:
        rows = await staff_appointments.events(conn, appointment_id, limit + 1, after)
    items, next_cursor = page(rows, limit, lambda r: (r["created_at"].isoformat(), r["id"]))
    return {"items": items, "next_cursor": next_cursor}


AppointmentStatus = Literal[
    "held", "booked", "confirmed", "cancelled", "expired", "completed", "no_show"
]


class AgendaQuery(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    day: date | None = Field(
        default=None, alias="date", description="Company-local day; default today"
    )
    resource_id: UUID | None = None


class AgendaAppointment(BaseModel):
    id: UUID
    reference_code: str
    status: AppointmentStatus
    start: datetime
    end: datetime
    service_id: UUID
    service_name: str
    client_id: UUID | None
    client_name: str | None
    party_size: int | None
    payment_status: Literal["unpaid", "partly_paid", "paid", "refunded"]


class AgendaResource(BaseModel):
    resource_id: UUID
    resource_name: str
    appointments: list[AgendaAppointment]


class AgendaOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    day: date = Field(alias="date")
    time_zone: str
    resources: list[AgendaResource]


@router.get("/agenda", response_model=AgendaOut)
async def get_agenda(query: Annotated[AgendaQuery, Query()], ctx: Staff) -> Any:
    """The day's appointments (company time) by resource name: `booked`, `confirmed`,
    `completed` and `no_show`, by start. Only resources with appointments are listed."""
    async with ctx.transaction() as conn:
        tz = ZoneInfo((await notifications.company_row(conn, ctx.company_id))["time_zone"])
        day = query.day or ctx.clock.now().astimezone(tz).date()
        start = datetime.combine(day, time(), tz)
        end = datetime.combine(day + timedelta(days=1), time(), tz)
        entries = await staff_appointments.agenda(conn, start, end, query.resource_id)

    def item(row: dict[str, Any]) -> dict[str, Any]:
        return row | {
            "start": row["period"].lower.astimezone(tz),
            "end": row["period"].upper.astimezone(tz),
        }

    resources = [
        {
            "resource_id": e.resource_id,
            "resource_name": e.resource_name,
            "appointments": [item(a) for a in e.appointments],
        }
        for e in entries
    ]
    return {"date": day, "time_zone": tz.key, "resources": resources}


class SearchQuery(BaseModel):
    """`from`/`to` bound the start (`[from, to)`); `outcome_missing=true` lists `booked`
    and `confirmed` appointments that have started (no outcome marked yet)."""

    model_config = ConfigDict(populate_by_name=True)

    from_: AwareDatetime | None = Field(default=None, alias="from")
    to: AwareDatetime | None = None
    status: list[AppointmentStatus] = Field(default_factory=list, max_length=7)
    resource_id: UUID | None = None
    client_id: UUID | None = None
    outcome_missing: bool = False

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.from_ is not None and self.to is not None and self.from_ >= self.to:
            raise ValueError("from must be before to")
        return self


@router.get("/appointments", response_model=Page[Appointment])
async def search_appointments(
    query: Annotated[SearchQuery, Query()], ctx: Staff, limit: Limit = 50, cursor: Cursor = None
) -> Any:
    """Appointments by start time."""
    after = decode_cursor(cursor, (datetime, UUID))
    filters = staff_appointments.Search(
        query.from_,
        query.to,
        tuple(query.status),
        query.resource_id,
        query.client_id,
        query.outcome_missing,
    )
    async with ctx.transaction() as conn:
        tz = ZoneInfo((await notifications.company_row(conn, ctx.company_id))["time_zone"])
        rows = await staff_appointments.search(conn, filters, ctx.clock.now(), limit + 1, after)
    items, next_cursor = page(rows, limit, lambda r: (r["period"].lower.isoformat(), r["id"]))
    return {"items": [appointment_out(r, tz) for r in items], "next_cursor": next_cursor}
