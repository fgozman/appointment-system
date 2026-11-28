"""Response models shared by several routers."""

from datetime import datetime, time
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, WithJsonSchema


def _without_offset(value: time) -> time:
    if value.tzinfo is not None:
        raise ValueError("a company wall time has no UTC offset")
    return value


# A time of day in the company's zone (quiet hours, check-in/check-out). JSON Schema's
# `format: time` is RFC 3339 `full-time`, which needs an offset, so it is described by pattern.
WallTime = Annotated[
    time,
    AfterValidator(_without_offset),
    WithJsonSchema(
        {
            "type": "string",
            "pattern": r"^([01][0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9](\.[0-9]{1,6})?)?$",
            "description": "Company wall time `HH:MM[:SS]`, no UTC offset",
        }
    ),
]


class CompanyUserOut(BaseModel):
    id: UUID
    email: str
    display_name: str | None
    roles: list[Literal["company_admin", "staff"]]
    status: Literal["invited", "active", "disabled"]
    invited_at: datetime | None
    last_seen_at: datetime | None
    created_at: datetime
