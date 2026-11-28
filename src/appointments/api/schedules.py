"""Schedule blocks and exceptions (SPEC 10.2 Admin; exceptions also staff)."""

import re
from datetime import date, datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from appointments.api.crud import Admin, AdminOrStaff, paged
from appointments.api.pagination import Cursor, Limit, Page, decode_cursor
from appointments.db.models import ScheduleBlock as BlockRow
from appointments.db.models import ScheduleException as ExceptionRow
from appointments.services import crud, schedules

router = APIRouter(prefix="/v1", tags=["admin"])

ClockTime = Annotated[str, Field(pattern=r"^(([01][0-9]|2[0-3]):[0-5][0-9]|24:00)$")]
_HH_MM = re.compile(r"^(\d{2}):(\d{2})$")


def to_minutes(value: str) -> int:
    match = _HH_MM.match(value)
    if match is None:  # the ClockTime pattern guarantees a match
        raise ValueError(f"not a clock time: {value!r}")
    return int(match[1]) * 60 + int(match[2])


def to_clock(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


class BlockCreate(BaseModel):
    """Weekly hours in the company time zone; `end` may be `24:00`. `valid_to` is
    inclusive; leave it out for an open-ended block."""

    model_config = ConfigDict(extra="forbid")

    weekday: Annotated[int, Field(ge=1, le=7, description="1 = Monday ... 7 = Sunday")]
    start: ClockTime
    end: ClockTime
    valid_from: date
    valid_to: date | None = None
    location_id: UUID | None = None

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if to_minutes(self.start) >= to_minutes(self.end):
            raise ValueError("start must be before end")
        if self.valid_to is not None and self.valid_to < self.valid_from:
            raise ValueError("valid_to must not be before valid_from")
        return self


class Block(BaseModel):
    id: UUID
    resource_id: UUID
    weekday: int
    start: str
    end: str
    valid_from: date
    valid_to: date | None
    location_id: UUID | None
    created_at: datetime


class BlockList(BaseModel):
    items: list[Block]


def block_out(row: dict[str, Any]) -> dict[str, Any]:
    valid_from, valid_to = schedules.range_dates(row["valid"])
    minutes = row["minutes"]
    return {
        **row,
        "start": to_clock(minutes.lower),
        "end": to_clock(minutes.upper),
        "valid_from": valid_from,
        "valid_to": valid_to,
    }


class ExceptionCreate(BaseModel):
    """Closed period or extra opening; no `resource_id` means the whole company."""

    model_config = ConfigDict(extra="forbid")

    resource_id: UUID | None = None
    kind: Literal["closed", "extra_open"]
    start: AwareDatetime
    end: AwareDatetime
    reason: Annotated[str, Field(max_length=500)] | None = None

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.start >= self.end:
            raise ValueError("start must be before end")
        return self


class AffectedAppointment(BaseModel):
    id: UUID
    reference_code: str
    status: str
    service_id: UUID
    resource_id: UUID
    client_id: UUID | None
    start: datetime
    end: datetime


class ScheduleExceptionOut(BaseModel):
    id: UUID
    resource_id: UUID | None
    kind: Literal["closed", "extra_open"]
    start: datetime
    end: datetime
    reason: str | None
    created_at: datetime


class ScheduleExceptionCreated(ScheduleExceptionOut):
    affected_appointments: list[AffectedAppointment]


def exception_out(row: dict[str, Any]) -> dict[str, Any]:
    out = {**row, "start": row["period"].lower, "end": row["period"].upper}
    if "affected_appointments" in row:
        out["affected_appointments"] = [
            {**a, "start": a["period"].lower, "end": a["period"].upper}
            for a in row["affected_appointments"]
        ]
    return out


@router.get("/resources/{resource_id}/schedule-blocks", response_model=BlockList)
async def list_blocks(resource_id: UUID, ctx: AdminOrStaff) -> Any:
    async with ctx.transaction() as conn:
        rows = await schedules.blocks_of(conn, resource_id)
    return {"items": [block_out(r) for r in rows]}


@router.post("/resources/{resource_id}/schedule-blocks", response_model=Block, status_code=201)
async def create_block(resource_id: UUID, payload: BlockCreate, ctx: Admin) -> Any:
    """409 `schedule_overlap` (same resource) or `location_conflict` (same location)."""
    async with ctx.transaction() as conn:
        row = await schedules.create_block(
            conn,
            ctx.company_id,
            resource_id,
            weekday=payload.weekday,
            start_minute=to_minutes(payload.start),
            end_minute=to_minutes(payload.end),
            valid_from=payload.valid_from,
            valid_to=payload.valid_to,
            location_id=payload.location_id,
            now=ctx.clock.now(),
        )
    return block_out(row)


@router.delete("/schedule-blocks/{block_id}", status_code=204)
async def delete_block(block_id: UUID, ctx: Admin) -> Response:
    async with ctx.transaction() as conn:
        await crud.remove(conn, BlockRow, block_id)
    return Response(status_code=204)


@router.get("/schedule-exceptions", response_model=Page[ScheduleExceptionOut])
async def list_exceptions(
    ctx: AdminOrStaff, resource_id: UUID | None = None, limit: Limit = 50, cursor: Cursor = None
) -> Any:
    after = decode_cursor(cursor, (datetime, UUID))
    filters = [ExceptionRow.resource_id == resource_id] if resource_id else []
    async with ctx.transaction() as conn:
        rows = await crud.page(conn, ExceptionRow, ("created_at", "id"), limit + 1, after, *filters)
    result = paged(rows, limit, lambda r: (r["created_at"].isoformat(), r["id"]))
    result["items"] = [exception_out(r) for r in result["items"]]
    return result


@router.post("/schedule-exceptions", response_model=ScheduleExceptionCreated, status_code=201)
async def create_exception(payload: ExceptionCreate, ctx: AdminOrStaff) -> Any:
    """A closure returns the active appointments it overlaps, for staff to contact."""
    async with ctx.transaction() as conn:
        row = await schedules.create_exception(
            conn, ctx.company_id, **payload.model_dump(), now=ctx.clock.now()
        )
    return exception_out(row)


@router.delete("/schedule-exceptions/{exception_id}", status_code=204)
async def delete_exception(exception_id: UUID, ctx: AdminOrStaff) -> Response:
    async with ctx.transaction() as conn:
        await crud.remove(conn, ExceptionRow, exception_id)
    return Response(status_code=204)
