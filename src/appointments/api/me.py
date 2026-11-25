from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from appointments.api.dependencies import require
from appointments.auth.principal import Principal, PrincipalType

router = APIRouter(prefix="/v1", tags=["identity"])


class Me(BaseModel):
    type: PrincipalType
    subject: str
    company_id: UUID | None
    roles: list[str]
    scopes: list[str]
    expires_at: datetime | None


@router.get("/me", response_model=Me)
async def me(principal: Annotated[Principal, Depends(require())]) -> Me:
    """The authenticated principal: type, subject, company, roles, scopes, credential expiry."""
    return Me(
        type=principal.type,
        subject=principal.subject,
        company_id=principal.company_id,
        roles=list(principal.roles),
        scopes=sorted(principal.scopes),
        expires_at=principal.expires_at,
    )
