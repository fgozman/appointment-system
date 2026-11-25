"""Hotel stay rules per room type and arrival date (SPEC 10.2 Admin, BR-17)."""

from datetime import date, datetime
from typing import Annotated, Any, Self
from uuid import UUID

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from appointments.api.crud import Admin, paged
from appointments.api.pagination import Cursor, Limit, Page, decode_cursor
from appointments.db.models import StayRule as StayRuleRow
from appointments.domain.policies import NonNegativeInt, PositiveInt
from appointments.services import crud, schedules

router = APIRouter(prefix="/v1", tags=["admin"])


class StayRuleCreate(BaseModel):
    """Applies to arrivals from `date_from` to `date_to` (both inclusive)."""

    model_config = ConfigDict(extra="forbid")

    room_type: Annotated[str, Field(min_length=1, max_length=100)]
    date_from: date
    date_to: date
    min_nights: PositiveInt | None = None
    max_nights: PositiveInt | None = None
    closed_to_arrival: bool = False
    closed_to_departure: bool = False
    min_advance_days: NonNegativeInt | None = None
    max_advance_days: NonNegativeInt | None = None

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.date_to < self.date_from:
            raise ValueError("date_to must not be before date_from")
        for low, high in (("min_nights", "max_nights"), ("min_advance_days", "max_advance_days")):
            a, b = getattr(self, low), getattr(self, high)
            if a is not None and b is not None and a > b:
                raise ValueError(f"{low} must not exceed {high}")
        return self


class StayRule(StayRuleCreate):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    created_at: datetime

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        return self


def rule_out(row: dict[str, Any]) -> dict[str, Any]:
    first, last = schedules.range_dates(row["dates"])
    return {**row, "date_from": first, "date_to": last}


@router.get("/stay-rules", response_model=Page[StayRule])
async def list_stay_rules(
    ctx: Admin, room_type: str | None = None, limit: Limit = 50, cursor: Cursor = None
) -> Any:
    after = decode_cursor(cursor, (datetime, UUID))
    filters = [StayRuleRow.room_type == room_type] if room_type else []
    async with ctx.transaction() as conn:
        rows = await crud.page(conn, StayRuleRow, ("created_at", "id"), limit + 1, after, *filters)
    result = paged(rows, limit, lambda r: (r["created_at"].isoformat(), r["id"]))
    result["items"] = [rule_out(r) for r in result["items"]]
    return result


@router.post("/stay-rules", response_model=StayRule, status_code=201)
async def create_stay_rule(payload: StayRuleCreate, ctx: Admin) -> Any:
    """409 `stay_rule_overlap` when another rule for the room type covers these dates."""
    async with ctx.transaction() as conn:
        row = await schedules.create_stay_rule(
            conn, ctx.company_id, payload.model_dump(), ctx.clock.now()
        )
    return rule_out(row)


@router.delete("/stay-rules/{rule_id}", status_code=204)
async def delete_stay_rule(rule_id: UUID, ctx: Admin) -> Response:
    async with ctx.transaction() as conn:
        await crud.remove(conn, StayRuleRow, rule_id)
    return Response(status_code=204)
