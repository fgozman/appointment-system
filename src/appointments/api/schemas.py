"""Response models shared by several routers."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class CompanyUserOut(BaseModel):
    id: UUID
    email: str
    display_name: str | None
    roles: list[Literal["company_admin", "staff"]]
    status: Literal["invited", "active", "disabled"]
    invited_at: datetime | None
    last_seen_at: datetime | None
    created_at: datetime
