from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter(tags=["operations"])


class HealthStatus(BaseModel):
    status: str


@router.get("/health", response_model=HealthStatus)
async def health() -> HealthStatus:
    """Process liveness; touches no dependency."""
    return HealthStatus(status="ok")
