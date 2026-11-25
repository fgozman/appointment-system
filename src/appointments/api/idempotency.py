"""`Idempotency-Key` handling for creating POSTs (SPEC 10.1)."""

import uuid
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.api.dependencies import TenantContext
from appointments.api.errors import ApiError
from appointments.services import idempotency

IdempotencyKey = Annotated[
    uuid.UUID | None,
    Header(alias="Idempotency-Key", description="UUID; replays return the stored response"),
]


async def create_once(
    ctx: TenantContext,
    request: Request,
    key: uuid.UUID | None,
    payload: BaseModel,
    create: Callable[[AsyncConnection], Awaitable[dict[str, Any]]],
    status: int = 201,
) -> JSONResponse:
    """Run `create` (returning the JSON body) once per key, in one tenant transaction."""
    async with ctx.transaction() as conn:
        idempotent = None
        if key is not None:
            idempotent = idempotency.IdempotentRequest(
                key=key,
                method=request.method,
                path=request.url.path,
                body_hash=idempotency.body_hash(payload.model_dump(mode="json")),
            )
            try:
                stored = await idempotency.find(conn, idempotent, ctx.clock.now())
            except idempotency.IdempotencyMismatchError:
                raise ApiError(
                    422, "idempotency_mismatch", "Idempotency-Key was used with another request"
                ) from None
            if stored is not None:
                return JSONResponse(stored.body, status_code=stored.status)
        body = await create(conn)
        if idempotent is not None:
            await idempotency.save(
                conn,
                ctx.company_id,
                idempotent,
                idempotency.StoredResponse(status, body),
                ctx.clock.now(),
            )
    return JSONResponse(body, status_code=status)
