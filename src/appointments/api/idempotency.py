"""`Idempotency-Key` handling for creating POSTs (SPEC 10.1)."""

import uuid
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.api.dependencies import TenantContext
from appointments.api.errors import ApiError
from appointments.services import idempotency

IdempotencyKey = Annotated[
    uuid.UUID | None,
    Header(alias="Idempotency-Key", description="UUID; replays return the stored response"),
]


def _idempotent(
    request: Request, key: uuid.UUID, payload: BaseModel
) -> idempotency.IdempotentRequest:
    return idempotency.IdempotentRequest(
        key=key,
        method=request.method,
        path=request.url.path,
        body_hash=idempotency.body_hash(payload.model_dump(mode="json")),
    )


async def _stored(
    ctx: TenantContext, conn: AsyncConnection, idempotent: idempotency.IdempotentRequest
) -> idempotency.StoredResponse | None:
    try:
        return await idempotency.find(conn, idempotent, ctx.clock.now())
    except idempotency.IdempotencyMismatchError:
        raise ApiError(
            422, "idempotency_mismatch", "Idempotency-Key was used with another request"
        ) from None


async def run_once(
    ctx: TenantContext,
    request: Request,
    key: uuid.UUID | None,
    payload: BaseModel,
    run: Callable[[], Awaitable[dict[str, Any]]],
    status: int = 201,
) -> JSONResponse:
    """Like `create_once` for work that runs its own transactions (a conversation turn):
    the key is checked before and the response stored after. Of two concurrent first
    uses of a key, the first stored response is the one replayed."""
    if key is None:
        return JSONResponse(await run(), status_code=status)
    idempotent = _idempotent(request, key, payload)
    async with ctx.transaction() as conn:
        stored = await _stored(ctx, conn, idempotent)
    if stored is not None:
        return JSONResponse(stored.body, status_code=stored.status)
    body = await run()
    try:
        async with ctx.transaction() as conn:
            await idempotency.save(
                conn,
                ctx.company_id,
                idempotent,
                idempotency.StoredResponse(status, body),
                ctx.clock.now(),
            )
    except IntegrityError:
        async with ctx.transaction() as conn:
            stored = await _stored(ctx, conn, idempotent)
        if stored is not None:
            return JSONResponse(stored.body, status_code=stored.status)
    return JSONResponse(body, status_code=status)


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
            idempotent = _idempotent(request, key, payload)
            stored = await _stored(ctx, conn, idempotent)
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
