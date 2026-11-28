from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel

from appointments.observability import metrics
from appointments.services.readiness import NotReady, check_readiness

router = APIRouter(tags=["operations"])


class HealthStatus(BaseModel):
    status: Literal["ok"]


class NotReadyStatus(BaseModel):
    status: Literal["not_ready"]
    reason: NotReady


@router.get("/health", response_model=HealthStatus)
async def health() -> HealthStatus:
    """Process liveness; touches no dependency."""
    return HealthStatus(status="ok")


@router.get(
    "/ready",
    response_model=HealthStatus,
    responses={503: {"model": NotReadyStatus, "description": "Not ready for traffic"}},
)
async def ready(request: Request) -> HealthStatus | JSONResponse:
    """Database reachable, migrations at head and not draining."""
    state = request.app.state
    reason = await check_readiness(state.engine, state.expected_heads, state.drain)
    if reason is None:
        return HealthStatus(status="ok")
    body = NotReadyStatus(status="not_ready", reason=reason)
    return JSONResponse(body.model_dump(mode="json"), status_code=503)


@router.get("/metrics", include_in_schema=False)
async def prometheus_metrics() -> PlainTextResponse:
    """Prometheus metrics (DEPLOYMENT.md 13.1); private, never routed by the edge."""
    return PlainTextResponse(metrics.REGISTRY.render(), media_type="text/plain; version=0.0.4")
