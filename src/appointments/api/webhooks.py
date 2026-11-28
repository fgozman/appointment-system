"""Outgoing webhook endpoints and the delivery log (SPEC 10.2 Admin). Endpoints need a
user token (BR-23); signing secrets are shown once and stored encrypted (SPEC 13)."""

import ipaddress
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, HttpUrl
from pydantic.json_schema import SkipJsonSchema

from appointments.adapters.http_webhooks import is_public
from appointments.api.crud import Admin, paged
from appointments.api.dependencies import TenantContext, tenant
from appointments.api.pagination import Cursor, Limit, Page, decode_cursor
from appointments.db.models import WebhookDelivery as DeliveryRow
from appointments.db.models import WebhookEndpoint as EndpointRow
from appointments.domain.policies import unique
from appointments.services import crud, webhooks

router = APIRouter(prefix="/v1", tags=["admin"])

EndpointAdmin = Annotated[TenantContext, Depends(tenant("admin", user_token_required=True))]
EventType = Literal[
    "appointment.booked",
    "appointment.confirmed",
    "appointment.cancelled",
    "appointment.rescheduled",
    "appointment.auto_cancelled",
    "appointment.completed",
    "appointment.no_show",
    "inbox_item.created",
    "waitlist.offer_sent",
    "waitlist.offer_accepted",
    "waitlist.offer_expired",
]
SECRET_PREFIX = "whsec_"  # noqa: S105  # nosec B105 - a prefix, not a secret
SECRET_LENGTH = 40


def _https(url: HttpUrl) -> HttpUrl:
    if url.scheme != "https":
        raise ValueError("webhook URLs must use https")
    return url


def _not_private(url: HttpUrl) -> HttpUrl:
    """Obvious internal targets are refused here; the worker's transport checks every
    resolved address at delivery (SSRF)."""
    host = (url.host or "").strip("[]").rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost"):
        raise ValueError("webhook URLs must point to a public host")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return url  # a host name: resolved and checked at delivery
    if not is_public(str(address)):
        raise ValueError("webhook URLs must point to a public host")
    return url


HttpsUrl = Annotated[HttpUrl, AfterValidator(_https), AfterValidator(_not_private)]
EventTypes = Annotated[list[EventType], Field(min_length=1), AfterValidator(unique)]


class EndpointCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: HttpsUrl
    event_types: EventTypes
    active: bool = True


class EndpointPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: HttpsUrl | SkipJsonSchema[None] = None
    event_types: EventTypes | SkipJsonSchema[None] = None
    active: bool | SkipJsonSchema[None] = None


class Endpoint(BaseModel):
    id: UUID
    url: str
    event_types: list[str]
    active: bool
    created_at: datetime
    updated_at: datetime


class EndpointCreated(Endpoint):
    secret: str = Field(description="HMAC signing secret. Shown only in this response.")


class Delivery(BaseModel):
    id: UUID
    endpoint_id: UUID
    event_id: UUID
    event_type: str
    status: Literal["pending", "delivered", "retrying", "dead"]
    attempts: int
    next_attempt_at: datetime | None
    last_error: str | None
    delivered_at: datetime | None
    created_at: datetime


@router.get("/webhook-endpoints", response_model=Page[Endpoint])
async def list_endpoints(ctx: EndpointAdmin, limit: Limit = 50, cursor: Cursor = None) -> Any:
    after = decode_cursor(cursor, (datetime, UUID))
    async with ctx.transaction() as conn:
        rows = await crud.page(conn, EndpointRow, ("created_at", "id"), limit + 1, after)
    return paged(rows, limit, lambda r: (r["created_at"].isoformat(), r["id"]))


@router.post("/webhook-endpoints", response_model=EndpointCreated, status_code=201)
async def create_endpoint(payload: EndpointCreate, ctx: EndpointAdmin) -> Any:
    box = ctx.services.secret_box
    if box is None:
        raise RuntimeError("WEBHOOK_SECRET_ENCRYPTION_KEY is not configured")
    secret = SECRET_PREFIX + ctx.services.random.token(SECRET_LENGTH)
    now = ctx.clock.now()
    values = payload.model_dump(mode="json") | {
        "company_id": ctx.company_id,
        "secret_ciphertext": box.encrypt(secret),
        "created_at": now,
        "updated_at": now,
    }
    async with ctx.transaction() as conn:
        row = await crud.create(conn, EndpointRow, values)
    return {**row, "secret": secret}


@router.patch("/webhook-endpoints/{endpoint_id}", response_model=Endpoint)
async def patch_endpoint(endpoint_id: UUID, patch: EndpointPatch, ctx: EndpointAdmin) -> Any:
    changes = {
        k: v for k, v in patch.model_dump(mode="json", exclude_unset=True).items() if v is not None
    }
    async with ctx.transaction() as conn:
        return await crud.change(
            conn, EndpointRow, endpoint_id, changes | {"updated_at": ctx.clock.now()}
        )


@router.delete("/webhook-endpoints/{endpoint_id}", status_code=204)
async def deactivate_endpoint(endpoint_id: UUID, ctx: EndpointAdmin) -> Response:
    """Deactivates (the delivery log keeps referring to the endpoint)."""
    async with ctx.transaction() as conn:
        await crud.change(
            conn, EndpointRow, endpoint_id, {"active": False, "updated_at": ctx.clock.now()}
        )
    return Response(status_code=204)


@router.get("/webhook-deliveries", response_model=Page[Delivery])
async def list_deliveries(
    ctx: Admin,
    status: Literal["pending", "delivered", "retrying", "dead"] | None = None,
    endpoint_id: UUID | None = None,
    limit: Limit = 50,
    cursor: Cursor = None,
) -> Any:
    """Delivery log including dead letters."""
    after = decode_cursor(cursor, (datetime, UUID))
    filters = []
    if status is not None:
        filters.append(DeliveryRow.status == status)
    if endpoint_id is not None:
        filters.append(DeliveryRow.endpoint_id == endpoint_id)
    async with ctx.transaction() as conn:
        rows = await crud.page(conn, DeliveryRow, ("created_at", "id"), limit + 1, after, *filters)
    return paged(rows, limit, lambda r: (r["created_at"].isoformat(), r["id"]))


@router.post("/webhook-deliveries/{delivery_id}/retry", response_model=Delivery)
async def retry_delivery(delivery_id: UUID, ctx: Admin) -> Any:
    """Requeue a `dead` or `retrying` delivery now with fresh attempts (same event id);
    other statuses → 409 `invalid_transition`."""
    async with ctx.transaction() as conn:
        return await webhooks.retry(conn, delivery_id, ctx.clock.now())
